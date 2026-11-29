"""Le portrait d'un agent sur la face REST : le retirer, le dessiner.

- `DELETE /api/me/runner/triggers/{trigger_id}/avatar`          → retire l'image
- `POST   /api/me/runner/triggers/{trigger_id}/avatar/generate` → la dessine et la pose

Le DÉPÔT d'une image (multipart) est une route de nature, écrite à la main
(`api/media.agent_avatar_save`). Les trois passent par la retouche ordinaire
(`oto_trigger op=update avatar_url=…`, `_portrait_agent.poser`) : même droit de
modifier, mêmes gardes. Les règles du portrait : `_portrait_agent`.
"""
from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from . import _portrait_agent
from . import runner_triggers as RT
from ._authz import ORG_MEMBER
from ._types import Capability, DeclaredError, ResolvedCtx, RestBinding
from .registry import CAPABILITIES


class AgentAvatarClearInput(BaseModel):
    trigger_id: int


class AgentAvatarGenerateInput(BaseModel):
    trigger_id: int
    prompt: Optional[str] = Field(default=None, description=(
        "What to draw (at most 2000 characters). Omitted = a simple mascot-style icon "
        "from the agent's name, tagline and procedure."))


class AgentAvatarOut(BaseModel):
    ok: bool
    avatar_url: Optional[str] = None


def _retirer(ctx: ResolvedCtx, inp: AgentAvatarClearInput) -> dict:
    """La retouche ordinaire, `avatar_url=""` : son droit, ses gardes, son ménage."""
    RT._triggers_sync(ctx, RT.TriggerInput(op="update", trigger_id=inp.trigger_id,
                                           avatar_url=""))
    return {"ok": True, "avatar_url": None}


async def _clear(ctx: ResolvedCtx, inp: AgentAvatarClearInput) -> dict:
    return await run_in_threadpool(_retirer, ctx, inp)


async def _generate(ctx: ResolvedCtx, inp: AgentAvatarGenerateInput) -> dict:
    return {"ok": True,
            "avatar_url": await _portrait_agent.generer(ctx, inp.trigger_id, inp.prompt)}


_INCONNU = DeclaredError(404, "trigger_not_found",
                         "agent inconnu dans l'org, ou invisible pour l'appelant")
_INTERDIT = DeclaredError(403, "trigger_edit_forbidden",
                          "l'appelant voit l'agent mais ne peut pas le modifier")

CAPABILITIES += [
    Capability(
        key="runner.trigger.avatar.clear", handler=_clear, Input=AgentAvatarClearInput,
        Output=AgentAvatarOut, authz=ORG_MEMBER, mcp=None,
        description=("Retire l'image d'un agent (`avatar_url` → null). Le fichier stocké "
                     "est supprimé s'il est rangé sous le préfixe de cet agent. Même droit "
                     "que `oto_trigger op=update`."),
        rest=RestBinding("DELETE", "/api/me/runner/triggers/{trigger_id}/avatar"),
        errors=(_INCONNU, _INTERDIT),
    ),
    Capability(
        key="runner.trigger.avatar.generate", handler=_generate,
        Input=AgentAvatarGenerateInput, Output=AgentAvatarOut, authz=ORG_MEMBER, mcp=None,
        description=(
            "Dessine l'image d'un agent : un carré par l'outil d'images "
            "(`gemini_image_act`), appelé et facturé exactement comme lui (crédits de "
            "l'org, clé de l'org ou clé partagée accordée), rangé dans le stockage média "
            "public, puis posé sur l'agent (l'ancien fichier de l'agent est supprimé). "
            "Même droit que `oto_trigger op=update`, jugé avant toute dépense. Côté MCP : "
            "`oto_trigger op=generate_avatar`."),
        rest=RestBinding("POST", "/api/me/runner/triggers/{trigger_id}/avatar/generate"),
        errors=(_INCONNU, _INTERDIT, *_portrait_agent.REFUS_DESSIN),
    ),
]
