"""Exécuter un agrégat d'un tableau en lisant chaque ligne UNE fois.

Un agrégat lit forcément toutes les lignes qu'il compte : ce qui se paie par ligne est
tout son coût. La forme directe (`query._build_aggregate`) relit `data` jusqu'à sept fois
par emploi d'une colonne (`paths._REGLE_VALEUR`), et PostgreSQL la détoaste à chaque
fois. `source_unique` la remplace, quand les colonnes lues sont simples, par la source de
`lecture_unique` : `data` détoastée une fois, chaque valeur évaluée une fois."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from ..datastore.recherche import Recherche
from ._conn import _connect
from .lecture_unique import Lecture, valeurs_une_fois_sql
from .query import (_build_aggregate, _ds_filter_clauses, _ds_where, group_key,
                    thinnable_order_key, thinnable_read_keys)

__all__: list[str] = []


def _cles_lues(group_by, metrics: Optional[list]) -> Optional[set]:
    """Les colonnes que le regroupement et les métriques lisent, ou None quand l'une
    n'est pas une colonne simple (union, liste, couche) : la forme directe la sert."""
    champs = [group_by] if group_by else []
    conditions: list = []
    for m in metrics or []:
        if not isinstance(m, dict):
            return None
        if m.get("field"):
            champs.append(m["field"])
        if m.get("where"):
            if not isinstance(m["where"], (list, tuple)):
                return None
            _ds_filter_clauses(list(m["where"]))        # mal formée : lève, comme plus bas
            conditions.extend(m["where"])
    cles: set = set()
    for champ in champs:
        cle = thinnable_order_key(champ) if isinstance(champ, str) else None
        if cle is None:
            return None
        cles.add(cle)
    if conditions:
        lues = thinnable_read_keys(None, conditions)
        if lues is None:
            return None
        cles |= lues
    return cles


def source_unique(ns_id: int, group_by, metrics: Optional[list], q: Optional["Recherche"],
                  filters: Optional[list]) -> Optional[tuple[tuple[str, str, list], Lecture]]:
    """`(source, lecture)` à passer à `_build_aggregate`, ou None quand la forme directe
    reste la bonne : une colonne qui n'est pas simple, aucune colonne lue (compter les
    lignes ne lit pas `data`), ou une entrée mal formée — c'est elle qui la refuse, avec
    son message.

    Un filtre qui ne lit pas `data` (`_id`, dates de la ligne), qu'on ne sait pas isoler
    (couche, chemin de liste) et `q` restent à la source, où un index peut les servir ;
    les autres lisent la valeur déjà évaluée."""
    dedans: list = []
    apres: list = []
    try:
        _ds_where(ns_id, q, filters)      # mal formé, ou trop de filtres : lève
        cles = _cles_lues(group_by, metrics)
        if cles is None:
            return None
        for f in filters or []:
            lues = thinnable_read_keys(None, [f])
            (dedans if lues is None else apres).append(f)
            cles |= lues or set()
        if not cles:
            return None
        ou, ou_params = _ds_where(ns_id, q, dedans)
        table, params, lecture = valeurs_une_fois_sql(sorted(cles), ou, ou_params)
        clauses, clauses_params = _ds_filter_clauses(apres, lecture)
    except ValueError:
        return None
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    return (table, where, params + clauses_params), lecture


@dataclass(frozen=True)
class AgregatPret:
    """UN agrégat construit, donc validé (`_build_aggregate` lève sur une entrée mal
    formée) : il ne reste qu'à l'exécuter."""
    ns_id: int
    group_by: Any
    sql: str
    params: tuple
    noms: tuple          # `(alias SQL, nom servi)` par métrique, dans l'ordre demandé

    def groupe(self, valeur, mesures: dict) -> dict:
        """UN groupe tel que l'appelant le lit : sa valeur, puis ses métriques."""
        d: dict = {group_key(self.group_by): valeur} if self.group_by else {}
        for alias, nom in self.noms:
            v = mesures[alias]
            d[nom] = float(v) if isinstance(v, Decimal) else v
        return d


def preparer(ns_id: int, *, group_by=None, metrics: Optional[list] = None,
             q: Optional["Recherche"] = None, filters: Optional[list] = None,
             limit: int = 1000) -> AgregatPret:
    """Construit l'agrégat sans rien lire. Lève `ValueError` sur une entrée mal formée."""
    unique = source_unique(ns_id, group_by, metrics, q, filters)
    if unique is None:
        sql, params, noms = _build_aggregate(ns_id, group_by, metrics, q, filters, limit)
    else:
        source, lecture = unique
        sql, params, noms = _build_aggregate(ns_id, group_by, metrics, q, filters, limit,
                                             lecture=lecture, source=source)
    return AgregatPret(ns_id=ns_id, group_by=group_by, sql=sql, params=tuple(params),
                       noms=tuple(noms))


def executer(pret: AgregatPret) -> list[dict]:
    with _connect() as conn:
        lignes = conn.execute(pret.sql, pret.params).fetchall()
    return [pret.groupe(r.get("grp"), r) for r in lignes]
