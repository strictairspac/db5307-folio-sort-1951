import logging
from pathlib import Path
from threading import Event, Thread
from time import sleep

from src.config.settings import ARTIFACTS, cache, engine
from src.services.domain import solve
from src.services.shelves import ensure_layout_on, reap
from src.services.workflow import claim, finish

HEARTBEAT = Path(ARTIFACTS) / 'worker-heartbeat'
REAP_INTERVAL = 2.0


def heartbeat(stop):
    while not stop.is_set():
        HEARTBEAT.touch()
        stop.wait(2)


def reclaim_loop(stop):
    """Release expired shelf holds even when nobody is reserving.

    Expiry is also enforced lazily on every shelf operation, so stopping this
    thread only delays the sweep; it never blocks another order from claiming
    freed slots.
    """
    while not stop.is_set():
        try:
            reap()
        except Exception:
            logging.exception('Shelf reaper failure')
        stop.wait(REAP_INTERVAL)


def work():
    HEARTBEAT.unlink(missing_ok=True)
    try:
        ensure_layout_on()
    except Exception:
        logging.exception('Shelf layout initialisation failed')
    stop_reaper = Event()
    Thread(target=reclaim_loop, args=(stop_reaper,), daemon=True).start()
    while True:
        try:
            job = claim()
            HEARTBEAT.touch()
            if not job:
                cache.brpop('worker:wake', timeout=1)
                continue
            run_id, token, payload = job
            stop = Event()
            thread = Thread(target=heartbeat, args=(stop,), daemon=True)
            thread.start()
            try:
                result = solve(payload, engine)
                finish(run_id, token, result=result)
            except (ValueError, KeyError, TypeError) as exc:
                finish(run_id, token, error=str(exc)[:500])
            except Exception:
                logging.exception('Domain run failed: %s', run_id)
                finish(run_id, token, error='后台执行失败，请检查输入或查看 worker 日志。')
            finally:
                stop.set()
                thread.join()
        except Exception:
            logging.exception('Worker loop failure')
            sleep(2)


if __name__ == '__main__':
    work()
