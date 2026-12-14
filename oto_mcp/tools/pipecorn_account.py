"""The account's searches, company lists and personas at Pipecorn — read by `pipecorn`, written by
`pipecorn_act` — and the people search by the full set of database filters (`advanced_search`).

**Reads, on `pipecorn`** (`READS`): `searches` (the account's searches, newest first, paged),
`lists` (its company lists), `personas`, `persona` (one), and `advanced_search`, which creates a
people search like `people` (`tools/pipecorn_searches.py`) and is read back with `people_result`.

**Writes, on `pipecorn_act`** (`lecture.ACTE`, the tool an MCP client asks to confirm,
`tests/test_convention_act.py`; each op classed in `tools/effets.py`): `update_lead_status`
(qualify or disqualify leads of a search), `delete_search`, `create_list`, `update_list` (append
companies), `create_persona`, `update_persona`, `delete_persona`.

**The caller's own key, always.** A search, a list or a persona belongs to the ACCOUNT behind the
key: on the shared key an index would list every org's, and a delete would remove another org's.
So every op here is refused, BEFORE anything is sent, on any key that is not the caller's own
(`_OWN_KEY`) — whatever the instance opens on the shared key (`platform.ops` never names them).

**No credit.** An index, a persona, a status, a deletion draw on nothing; a list's matching and
`advanced_search` draw on the plan's import and extraction limits, not on the enrichment balance.
Every call traces `quantity` 0 and `provider_credits` 0 — measured, never absent.

**Database only.** The library sends `live: false` on a list and on `advanced_search` (Pipecorn's own
default would also write a Sales Navigator list or search live). `advanced_search` requires a
`webhook_url`: the address is generated on the instance's own host and only acknowledges
(`pipecorn_receiver.py`) — the leads are read back with `people_result`.

Client calls are written out (`client.list_searches(…)`) for the version-skew probe."""
from __future__ import annotations

from typing import Any, Literal, Optional

from fastmcp import FastMCP
from mcp.types import ErrorData, INVALID_PARAMS

from .. import access, session_org
from ..mcp_errors import McpError
from ..waterfall.ordre import _OWN_KEY
from .lecture import ACTE

_NAME = "pipecorn"

#: The filters of `advanced_search` (beyond those `people` shares).
ADVANCED = ("keyword", "persona_id", "job_titles", "excluded_job_titles", "firstname", "lastname",
            "included_locations", "excluded_locations", "included_industries", "excluded_industries",
            "included_companies", "excluded_companies", "functions", "seniority_levels",
            "years_at_current_company", "years_in_current_position", "company_size")
#: The read ops of `pipecorn` served here, and the arguments each takes (beyond `op`).
READS = {"searches": {"enriched", "page", "per_page", "cursor"},
         "lists": {"page", "per_page", "cursor"},
         "personas": set(),
         "persona": {"persona_id"},
         "advanced_search": {*ADVANCED, "limit"}}
#: What a persona carries, on create and update.
PERSONA = ("name", "description", "job_titles", "excluded_job_titles", "ai_expand_job_titles",
           "job_title_languages", "included_industries", "excluded_industries", "included_locations",
           "excluded_locations", "company_size")
#: The ops of `pipecorn_act`, and the arguments each takes (beyond `op`).
ACTS = {"update_lead_status": {"search_id", "lead_ids", "status", "reason"},
        "delete_search": {"search_id"},
        "create_list": {"name", "companies"},
        "update_list": {"list_id", "companies"},
        "create_persona": set(PERSONA),
        "update_persona": {"persona_id", *PERSONA},
        "delete_persona": {"persona_id"}}
#: How many people `advanced_search` extracts when `limit` is not given (Pipecorn's own default is
#: the whole estimated size, up to 2500 — the plan's extraction limit drained by one call).
DEFAULT_LIMIT = 25


def _bad(msg: str) -> McpError:
    return McpError(ErrorData(code=INVALID_PARAMS, message=msg))


def _client(op: str) -> PipecornClient:
    """The client on the caller's OWN key, or a refusal before anything is sent."""
    from oto.tools.pipecorn import PipecornClient
    rc = access.resolve_credential(_NAME, check_usage=False)
    if rc.mode not in _OWN_KEY:
        from ..auth.hooks import current_user_sub_from_token
        from .. import links
        sub = current_user_sub_from_token()
        raise _bad(
            f"pipecorn op={op!r} needs your own Pipecorn key: searches, lists and personas belong to "
            "the account behind the key, and the shared key is not yours. Set your own key"
            f"{links.ou_poser_la_cle(sub, org=access.current_org(sub), connecteur=_NAME)}. "
            "Nothing was done.")
    return PipecornClient(api_key=rc.key)


def _send(fn):
    """The call, Pipecorn's refusals translated as the `pipecorn` tool does."""
    from oto.tools.common.errors import UpstreamHTTPError
    from oto.tools.pipecorn import PipecornUnreadable

    from .pipecorn_shared import upstream_message
    try:
        answer = fn()
    except ValueError as e:
        raise _bad(f"{e} Nothing was done.")
    except PipecornUnreadable as e:
        raise McpError(ErrorData(
            code=INVALID_PARAMS,
            message=f"Refusal `pipecorn_unreadable_answer`: Pipecorn answered something that is not "
                    f"JSON ({e}). Read the state back before trying again.",
            data={"code": "pipecorn_unreadable_answer", "retryable": False}))
    except UpstreamHTTPError as e:
        raise _bad(upstream_message(e, False))
    session_org.note_call_trace(quantity=0, provider_credits=0)
    return answer


def read(op: str, given: dict) -> dict:
    """One read op of `pipecorn`, on the caller's own key."""
    client = _client(op)
    if op == "searches":
        return _send(lambda: client.list_searches(
            enriched=given.get("enriched"), page=given.get("page"), per_page=given.get("per_page"),
            cursor=given.get("cursor")))
    if op == "lists":
        return _send(lambda: client.list_lists(page=given.get("page"), per_page=given.get("per_page"),
                                               cursor=given.get("cursor")))
    if op == "personas":
        return _send(lambda: client.list_personas())
    if op == "persona":
        if not given.get("persona_id"):
            raise _bad("op='persona' needs the `persona_id` (op='personas' lists them). Nothing was done.")
        return _send(lambda: client.get_persona(given["persona_id"]))
    return _advanced(client, given)


def _advanced(client, given: dict) -> dict:
    from .. import pipecorn_receiver
    filters = {k: given.get(k) for k in ADVANCED if k not in ("firstname", "lastname")}
    answer = _send(lambda: client.advanced_search(
        webhook_url=pipecorn_receiver.url_de_reception(), name="Advanced search",
        first_name=given.get("firstname"), last_name=given.get("lastname"),
        limit=DEFAULT_LIMIT if given.get("limit") is None else given["limit"], **filters))
    message = answer.get("message") if isinstance(answer, dict) else None
    search_id = message.get("id") if isinstance(message, dict) else None
    if not search_id:
        raise McpError(ErrorData(
            code=INVALID_PARAMS,
            message="Refusal `pipecorn_search_not_created`: Pipecorn answered without a search id — "
                    f"{str(answer)[:300]}. Do not create it again blindly: it may be queued.",
            data={"code": "pipecorn_search_not_created", "retryable": False}))
    return {"found": True, "search_id": search_id, "status": "ongoing", "pipecorn_credits": 0,
            "expected_count": message.get("expected_profiles_count"),
            "next_step": f"Call pipecorn(op='people_result', search_id='{search_id}') in a few seconds; "
                         "reads are free."}


def act(op: str, given: dict) -> dict:
    """One op of `pipecorn_act`, on the caller's own key."""
    needs = {"update_lead_status": ("search_id", "lead_ids", "status"), "delete_search": ("search_id",),
             "create_list": ("name", "companies"), "update_list": ("list_id", "companies"),
             "create_persona": ("name", "job_titles"), "update_persona": ("persona_id",),
             "delete_persona": ("persona_id",)}[op]
    missing = [k for k in needs if given.get(k) in (None, "", [])]
    if missing:
        raise _bad(f"op='{op}' needs {', '.join(f'`{k}`' for k in missing)}. Nothing was done.")
    client = _client(op)
    persona = {k: given.get(k) for k in PERSONA}
    calls = {
        "update_lead_status": lambda: client.update_search_lead_status(
            given["search_id"], lead_ids=given["lead_ids"], status=given["status"],
            reason=given.get("reason")),
        "delete_search": lambda: client.delete_search(given["search_id"]),
        "create_list": lambda: client.create_list(name=given["name"], companies=given["companies"]),
        "update_list": lambda: client.update_list(given["list_id"], companies=given["companies"]),
        "create_persona": lambda: client.create_persona(**persona),
        "update_persona": lambda: client.update_persona(given["persona_id"], **persona),
        "delete_persona": lambda: client.delete_persona(given["persona_id"]),
    }
    answer = _send(calls[op])
    if op in ("create_list", "update_list") and isinstance(answer, dict) and answer.get("id"):
        answer = {**answer, "next_step": f"Call pipecorn(op='companies_result', list_id='{answer['id']}') "
                                         "until it is FINISHED; reads are free."}
    return answer


def register_act(mcp: FastMCP) -> None:
    @mcp.tool(name="pipecorn_act", annotations=ACTE)
    def pipecorn_act(
        op: Literal["update_lead_status", "delete_search", "create_list", "update_list",
                    "create_persona", "update_persona", "delete_persona"],
        search_id: Optional[str] = None,
        lead_ids: Optional[list[str]] = None,
        status: Optional[Literal["qualified", "disqualified"]] = None,
        reason: Optional[str] = None,
        list_id: Optional[str] = None,
        name: Optional[str] = None,
        companies: Optional[list[dict[str, Any]]] = None,
        persona_id: Optional[str] = None,
        description: Optional[str] = None,
        job_titles: Optional[list[str]] = None,
        excluded_job_titles: Optional[list[str]] = None,
        ai_expand_job_titles: Optional[bool] = None,
        job_title_languages: Optional[list[Literal["fr", "en", "es", "de", "it", "pt", "nl"]]] = None,
        included_industries: Optional[list[str]] = None,
        excluded_industries: Optional[list[str]] = None,
        included_locations: Optional[list[str]] = None,
        excluded_locations: Optional[list[str]] = None,
        company_size: Optional[list[str]] = None,
    ) -> dict:
        """Pipecorn — change the searches, company lists and personas of YOUR Pipecorn account
        (your own key only). No credit.

        op="update_lead_status" — mark leads of a search `qualified` or `disqualified`:
          `search_id`, `lead_ids` (the `lead_id` pipecorn(op='people_result') returns, 1 to
          1000), `status`; `reason` why they are disqualified (replaces their current reason;
          qualifying clears it).
        op="delete_search" — delete a search and its leads, for good: `search_id`.
        op="create_list" — a company list from named companies: `name`, `companies`
          [{name, domain?, country_code? ("FR"), linkedin_url?}] (a LinkedIn page is a sure
          match). Matched in Pipecorn's database; read it with pipecorn(op='companies_result',
          list_id=…) until FINISHED.
        op="update_list" — append `companies` to the list `list_id` (no duplicates); its
          import restarts.
        op="create_persona" — `name`, `job_titles` (one at least); `excluded_job_titles`,
          `included_industries` / `excluded_industries` (LinkedIn industry ids),
          `included_locations` / `excluded_locations` (location ids), `company_size`
          ("Self-employed", "1-10", "11-50", "51-200", "201-500", "501-1000", "1001-5000",
          "5001-10000", "10001+"), `description`; `ai_expand_job_titles=True` adds title
          variations, in `job_title_languages`. Its `uuid` feeds pipecorn(op='advanced_search',
          persona_id=…).
        op="update_persona" — `persona_id` and the fields to change: each REPLACES the current
          value (a list whole; [] empties an exclusion or a filter); the rest is kept.
        op="delete_persona" — delete a persona, for good: `persona_id`.
        Read them first with pipecorn(op='searches' | 'lists' | 'personas' | 'persona').
        """
        given = {"search_id": search_id, "lead_ids": lead_ids, "status": status, "reason": reason,
                 "list_id": list_id, "name": name, "companies": companies, "persona_id": persona_id,
                 "description": description, "job_titles": job_titles,
                 "excluded_job_titles": excluded_job_titles,
                 "ai_expand_job_titles": ai_expand_job_titles,
                 "job_title_languages": job_title_languages,
                 "included_industries": included_industries,
                 "excluded_industries": excluded_industries,
                 "included_locations": included_locations, "excluded_locations": excluded_locations,
                 "company_size": company_size}
        stray = sorted(k for k, v in given.items() if v is not None and k not in ACTS[op])
        if stray:
            raise _bad(f"op='{op}' does not take {', '.join(f'`{k}`' for k in stray)}. "
                       "Nothing was done.")
        return act(op, given)
