"""`python -m app` runs the whole site: web workers plus supervised PDF workers and the language-model process."""
import multiprocessing as mp
import signal
import subprocess
import sys
import time

from . import brain, config, db, worker


def main() -> None:
    db.init()
    with db.write() as c:
        if not config.CLOUD:  # anything half-done when we last stopped goes back in the queue; online, another server may be on it
            c.execute("UPDATE documents SET status='queued' WHERE id IN (SELECT doc_id FROM jobs WHERE worker IS NOT NULL)")
            c.execute("UPDATE jobs SET worker=NULL, attempts=0 WHERE worker IS NOT NULL")
        c.execute("DELETE FROM sessions WHERE expires < ?", (time.time(),))
        c.execute("DELETE FROM rates WHERE start < ?", (time.time() - 86400,))

    ctx = mp.get_context("spawn")

    def start(name):
        p = ctx.Process(target=brain.main if name == "brain" else worker.main, args=() if name == "brain" else (name,), name=name, daemon=True)
        p.start()
        return p

    # online, each file is read by the request that asks for it (cloud.py), so no workers wait here
    procs = {} if config.CLOUD else {f"pdf-{i}": start(f"pdf-{i}") for i in range(config.PDF_WORKERS)}
    procs["brain"] = start("brain")
    web = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--host", config.HOST, "--port", str(config.PORT),
                            "--workers", str(config.WEB_WORKERS), "--no-access-log", "--timeout-keep-alive", "30"])
    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    while not stopping and web.poll() is None:
        time.sleep(0.5)
        for name, p in list(procs.items()):
            if not p.is_alive() and not stopping:
                print(f"{name} exited with code {p.exitcode}; restarting", flush=True)
                worker.release(name)
                time.sleep(1 if name == "brain" else 0)
                procs[name] = start(name)
    if web.poll() is None:
        web.terminate()
        web.wait(20)
    for p in procs.values():
        p.terminate()
    sys.exit(0 if stopping else 1)


if __name__ == "__main__":
    main()
