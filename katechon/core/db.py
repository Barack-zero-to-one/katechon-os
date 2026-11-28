"""
Accès PostgreSQL du bot : pool de connexions, disjoncteur, helpers de requête
et verrou d'ordre par tontine.

Extrait de barack_corp_v9_18.py. Le pool est un état de CE module : le bot
ne garde aucune copie de _db_pool et passe par configurer(), init_pool(),
fermer_pool(), reinitialiser_pool() et pool_actif(). reinitialiser_pool()
ferme l'ancien pool avant d'en ouvrir un neuf ; init_pool(), comme avant
l'extraction, en ouvre un sans fermer celui qui existe. Aucune dépendance
au bot.
"""
import logging
import os
import threading
import time as time_module
from typing import Optional

import psycopg2
from psycopg2 import pool as pg_pool

__all__ = [
    "configurer", "init_pool", "fermer_pool", "reinitialiser_pool", "pool_actif",
    "get_conn", "q", "release_conn", "fetchone", "fetchall", "verrou_ordre_tontine",
]

log = logging.getLogger("BarackCorp")   # même logger que le bot : sortie inchangée
_config: dict = {}

_db_pool: Optional[pg_pool.ThreadedConnectionPool] = None
_db_pool_lock = threading.Lock()   # protège init_pool() et la réinitialisation dans get_conn()

DB_MINCONN, DB_MAXCONN = 10, 80
# Pool plein : un appelant attend qu'une connexion soit rendue au lieu d'échouer.
# Un pool plein n'est pas une panne : ni compté par le disjoncteur, ni reconstruit.
DB_ATTENTE_CONN_S = float(os.getenv("DB_ATTENTE_CONN_S", "30"))
_conn_rendue = threading.Condition()     # réveille les appelants en attente
# Pool d'origine de chaque connexion prêtée : après une reconstruction, une connexion
# encore tenue retourne à l'ancien pool (et y est fermée) au lieu d'être tuée en route.
_origine: dict = {}
_origine_lock = threading.Lock()
_retires: set = set()                    # id() des pools retirés par reinitialiser_pool

def configurer(host, port, dbname, user, password) -> None:
    """Paramètres de connexion, fournis une fois par le bot (seul lecteur des PG_*)."""
    _config.update(host=host, port=port, dbname=dbname, user=user, password=password)


def _creer_pool():
    if not _config:
        raise RuntimeError("db.configurer() n'a pas été appelé : paramètres PostgreSQL absents")
    pool = pg_pool.ThreadedConnectionPool(
        minconn=DB_MINCONN,
        maxconn=DB_MAXCONN,
        host=_config["host"], port=_config["port"], dbname=_config["dbname"],
        user=_config["user"], password=_config["password"],
        connect_timeout=10,
        keepalives=1,
        keepalives_idle=30,
        keepalives_interval=10,
        keepalives_count=5,
        application_name="TontineBotPro_v9.18",
        options="-c timezone=Africa/Douala",
    )
    log.info(f"✅ Pool PostgreSQL initialisé (10–80 connexions) | "
             f"{_config['host']}:{_config['port']}/{_config['dbname']}")
    return pool


def init_pool():
    """Initialise le pool de connexions au démarrage."""
    global _db_pool
    _db_pool = _creer_pool()


def fermer_pool(attente_verrou: float = 5.0) -> None:
    """Ferme toutes les connexions du pool (arrêt du bot).

    Le pool fermé reste en place, comme avant l'extraction : un appel tardif
    à get_conn() échoue (PoolError) au lieu d'ouvrir en douce un pool neuf que
    plus rien ne fermerait. L'arrêt n'attend le verrou qu'un temps borné, pour
    ne pas rester bloqué derrière une reconstruction en cours."""
    pris = _db_pool_lock.acquire(timeout=attente_verrou)
    try:
        if _db_pool is not None:
            try:
                _db_pool.closeall()
            except Exception:
                pass
    finally:
        if pris:
            _db_pool_lock.release()


def _retirer(pool) -> None:
    """Retire un ancien pool sans tuer les transactions en cours : ses connexions
    libres sont fermées tout de suite ; celles encore tenues le seront quand
    release_conn les rendra (putconn(close=True))."""
    _retires.add(id(pool))
    try:
        with pool._lock:
            libres = list(pool._pool)
            pool._pool.clear()
            pool.minconn = 0
            vide = not pool._used
        for c in libres:
            try:
                c.close()
            except Exception:
                pass
        if vide:
            pool.closeall()
            _retires.discard(id(pool))
    except Exception:
        pass


def reinitialiser_pool() -> None:
    """Remplace le pool courant par un neuf, sous le verrou du pool. L'ancien est
    retiré (connexions libres fermées, connexions tenues fermées à leur retour),
    jamais vidé par closeall() sous les pieds d'un thread en pleine transaction.
    Seul chemin de remplacement : get_conn et l'auto-réparation du bot."""
    global _db_pool
    with _db_pool_lock:
        ancien = _db_pool
        _db_pool = None
        init_pool()
    if ancien is not None:
        _retirer(ancien)
    with _conn_rendue:
        _conn_rendue.notify_all()


def pool_actif() -> bool:
    return _db_pool is not None and not _db_pool.closed


# ── Circuit breaker DB — protection contre saturation ────────────────────
_db_failures      = 0
_db_last_failure  = 0
_DB_MAX_FAILURES  = 10
_DB_RESET_AFTER   = 60  # secondes
_db_circuit_lock  = threading.Lock()   # protège le check-then-act atomique

def _db_circuit_open() -> bool:
    """True si le circuit est ouvert (DB en panne) → on évite de marteler."""
    global _db_failures, _db_last_failure
    with _db_circuit_lock:
        if _db_failures < _DB_MAX_FAILURES:
            return False
        if time_module.time() - _db_last_failure > _DB_RESET_AFTER:
            _db_failures = 0
            return False
        return True


def _db_record_failure():
    global _db_failures, _db_last_failure
    with _db_circuit_lock:
        _db_failures += 1
        _db_last_failure = time_module.time()


def _db_record_success():
    global _db_failures
    with _db_circuit_lock:
        if _db_failures > 0:
            _db_failures = max(0, _db_failures - 1)


def _pool_sature(pool, e) -> bool:
    """Le pool est-il simplement plein (toutes ses connexions prêtées) ?"""
    return pool is not None and not pool.closed and "exhausted" in str(e)


def get_conn(retries: int = 3, attente: Optional[float] = None):
    """
    Récupère une connexion depuis le pool.
    Pool plein : attend qu'une connexion soit rendue, jusqu'à `attente` secondes
    (DB_ATTENTE_CONN_S par défaut), sans compter de panne ni reconstruire le pool.
    Connexion morte ou base injoignable : `retries` essais, puis reconstruction.
    Toujours appeler release_conn() pour la rendre au pool.
    """
    global _db_pool
    with _db_pool_lock:
        if _db_pool is None:
            init_pool()

    if _db_circuit_open():
        log.warning("⚠️ Circuit breaker DB ouvert — attente 60s")
        time_module.sleep(2)

    attente = DB_ATTENTE_CONN_S if attente is None else attente
    fin_attente = None
    last_err = None
    attempt = 0
    while attempt < retries:
        pool = _db_pool
        try:
            conn = pool.getconn()
            # Connexion morte ? (keepalives gèrent la détection réseau)
            if getattr(conn, "closed", False):
                try:
                    pool.putconn(conn, close=True)
                except Exception:
                    pass
                conn = pool.getconn()
                # Fix 6 : vérifier aussi la connexion de remplacement
                if getattr(conn, "closed", False):
                    raise pg_pool.PoolError("Connexion de remplacement également fermée")
            conn.autocommit = False
            with _origine_lock:
                _origine[id(conn)] = pool
            _db_record_success()
            return conn
        except pg_pool.PoolError as e:
            if _pool_sature(pool, e):
                if fin_attente is None:
                    fin_attente = time_module.monotonic() + attente
                reste = fin_attente - time_module.monotonic()
                if reste > 0:
                    with _conn_rendue:
                        _conn_rendue.wait(timeout=min(reste, 0.25))
                    continue
                log.warning(f"⚠️ Pool PostgreSQL plein depuis {attente:.0f}s — aucune connexion libre")
                raise pg_pool.PoolError(f"pool saturé : aucune connexion libre en {attente:.0f}s")
            last_err = e
        except (psycopg2.OperationalError, psycopg2.InterfaceError) as e:
            last_err = e
        _db_record_failure()
        attempt += 1
        log.warning(f"⚠️ DB connexion échec {attempt}/{retries} : {str(last_err)[:100]}")
        if attempt < retries:
            time_module.sleep(2 ** (attempt - 1))  # 1s, 2s, 4s
            # Réinitialiser le pool si trop d'échecs — protégé par lock
            if _db_failures >= _DB_MAX_FAILURES // 2:
                reinitialiser_pool()
    raise last_err or RuntimeError("Impossible d'obtenir une connexion DB")


def q(conn, sql: str, params=None):
    cur = conn.cursor()
    cur.execute(sql, params or ())
    return cur


def release_conn(conn):
    """Rend la connexion au pool qui l'a prêtée. Rollback auto si transaction non
    commitée. Une connexion d'un pool retiré est fermée à son retour."""
    if not conn:
        return
    with _origine_lock:
        pool = _origine.pop(id(conn), None)
    pool = pool or _db_pool
    if not pool:
        return
    try:
        try:
            conn.rollback()
        except Exception:
            try:
                pool.putconn(conn, close=True)
            except Exception:
                pass
            return
        retire = id(pool) in _retires
        try:
            pool.putconn(conn, close=retire)
        except Exception:
            pass
        if retire and not pool._used:
            try:
                pool.closeall()           # pool retiré, dernière connexion rendue
            except Exception:
                pass
            _retires.discard(id(pool))
    finally:
        with _conn_rendue:
            _conn_rendue.notify()


def fetchone(conn, sql: str, params=None) -> Optional[dict]:
    cur  = q(conn, sql, params)
    row  = cur.fetchone()
    if row is None:
        return None
    cols = [d[0] for d in cur.description]
    return dict(zip(cols, row))


def fetchall(conn, sql: str, params=None) -> list:
    cur  = q(conn, sql, params)
    rows = cur.fetchall()
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in rows]


# ── FORTERESSE concurrence : verrou d'ordre par tontine ────────────────────
_ORDRE_LOCK_NS = 42   # namespace advisory lock dédié aux mutations d'ordre

def verrou_ordre_tontine(conn, tontine_id: int):
    """
    Mutex STRICT par tontine sur les mutations d'ordre de liste_passage
    (pg_advisory_xact_lock, relâché automatiquement au COMMIT/ROLLBACK).

    Sérialise les writers d'une MÊME tontine (reclassement retard, MODIF_ORDRE,
    duplication de cycle, saisie de liste) sans jamais bloquer les autres tontines
    — 100 groupes à 16h05 restent pleinement parallèles.

    À appeler comme PREMIER statement de toute transaction qui modifie `ordre`.
    Couplé à la contrainte UNIQUE(tontine,cycle,ordre) DEFERRABLE : le lock
    garantit l'absence de writer concurrent, la contrainte deferrable tolère les
    doublons transitoires d'une permutation jusqu'au commit. Défense en profondeur.
    """
    q(conn, "SELECT pg_advisory_xact_lock(%s, %s)", (_ORDRE_LOCK_NS, int(tontine_id)))
