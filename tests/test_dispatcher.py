"""Pytest conversion of the legacy standalone dispatcher demo (Phase 2.1).

The original exercised submission, exception propagation, UnfinishedJobs
stalling, wait(), and iterator resumption — but only printed. Same
scenarios, now asserted and fast.
"""

import queue
import time
import uuid

import pytest

from radssh.dispatcher import Dispatcher, UnfinishedJobs


def _work(seconds, tag, token=None):
    time.sleep(seconds)
    if tag == "explode":
        raise ValueError("job deliberately failed")
    return f"{tag}:{seconds}:{token}"


def test_dynamic_expansion_submit_does_not_crash():
    # Pre-fix: submit() called self.inQ.size() — queue.Queue has qsize()
    # only — so a dynamic dispatcher raised AttributeError on its first
    # submit: the backlog check runs whenever dynamic is on
    # threadpool_size=10 exactly: start_threads(10) must be able to start
    # all ten, or it turns dynamic off (pool at cap) and skips the check
    dispatcher = Dispatcher(queue.Queue(), threadpool_size=10, dynamic_expansion=True)
    try:
        assert dispatcher.dynamic
        job_id = dispatcher.submit(_work, 0, "dynamic")
        dispatcher.wait()
        results = dict(dispatcher.async_results(0))
        assert results[job_id].completed is True
        assert results[job_id].result == "dynamic:0:None"
    finally:
        dispatcher.terminate()


def test_all_jobs_collected_with_matching_ids():
    dispatcher = Dispatcher(queue.Queue(), threadpool_size=3)
    try:
        ids = [dispatcher.submit(_work, 0.01, "job", token=str(uuid.uuid4())) for _ in range(10)]
        dispatcher.wait()
        results = list(dispatcher.async_results(0))
        assert len(results) == 10
        assert {job_id for job_id, _ in results} == set(ids)
        assert all(summary.completed for _, summary in results)
    finally:
        dispatcher.terminate()


def test_failed_job_returns_exception_as_result():
    dispatcher = Dispatcher(queue.Queue(), threadpool_size=2)
    try:
        ok_id = dispatcher.submit(_work, 0.01, "fine")
        bad_id = dispatcher.submit(_work, 0.01, "explode")
        dispatcher.wait()
        results = dict(dispatcher.async_results(0))
        assert results[ok_id].completed is True
        assert results[bad_id].completed is False
        assert isinstance(results[bad_id].result, ValueError)
    finally:
        dispatcher.terminate()


def test_stalled_results_raise_unfinished_then_wait_drains():
    dispatcher = Dispatcher(queue.Queue(), threadpool_size=1)
    try:
        dispatcher.submit(_work, 0.5, "slow")
        with pytest.raises(UnfinishedJobs) as excinfo:
            list(dispatcher.async_results(timeout=0.05))
        assert excinfo.value.args == (1, 1)
        dispatcher.wait()
        drained = list(dispatcher.async_results(0))
        assert len(drained) == 1
        assert drained[0][1].completed is True
    finally:
        dispatcher.terminate()


def test_iterator_on_null_outq_ends_without_pep479_runtime_error():
    # async_results must end its iteration with a plain return when there is
    # no results queue at all: raising StopIteration inside a generator became
    # RuntimeError under PEP 479 (audit evidence 9)
    dispatcher = Dispatcher(outQ=None, threadpool_size=1)
    try:
        assert list(dispatcher.async_results(0.1)) == []
    finally:
        dispatcher.terminate()


def test_a_job_exiting_does_not_retire_the_worker():
    # R17: SystemExit (a plugin calling sys.exit()) escaped the Exception
    # handler and killed the worker thread - the pool shrank silently and
    # the job was never recorded
    import threading

    from radssh.dispatcher import generic_dispatch

    q_in, q_out = queue.Queue(), queue.Queue()
    worker = threading.Thread(target=generic_dispatch, args=(q_in, q_out), daemon=True)
    worker.start()

    def boom():
        raise SystemExit("plugin called sys.exit")

    q_in.put((1, boom, (), {}))
    _job_id, summary = q_out.get(timeout=5)
    assert not summary.completed
    assert isinstance(summary.result, SystemExit)

    # the pool did not shrink: a second job still runs on this worker
    q_in.put((2, lambda: 42, (), {}))
    assert q_out.get(timeout=5)[1].result == 42
    assert worker.is_alive()
    q_in.put(None)
    worker.join(timeout=5)
