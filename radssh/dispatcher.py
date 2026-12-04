#
# Copyright (c) 2014, 2016, 2018, 2020 LexisNexis Risk Data Management Inc.
#
# This file is part of the RadSSH software package.
#
# RadSSH is free software, released under the Revised BSD License.
# You are permitted to use, modify, and redistribute this software
# according to the Revised BSD License, a copy of which should be
# included with the distribution as file LICENSE.txt
#

"""
Dispatcher Module
"""

import logging
import queue
import threading
import time
import traceback
from collections.abc import Callable, Iterator
from itertools import count
from typing import Any


class UnfinishedJobs(Exception):
    """Exception raised by async_results() iterator when queue is stalled"""

    def __init__(self, remaining: int, total: int) -> None:
        Exception.__init__(self, remaining, total)
        self.message = f"Waiting on {int(remaining):d} of {int(total):d} results"


class JobSummary:
    """Dispatcher info returned from a submitted Job"""

    def __init__(
        self,
        completed: bool,
        job_id: int,
        result: Any,
        start_time: float | None = None,
        **kwargs: Any,
    ) -> None:
        self.job_id = job_id
        self.result = result
        self.completed = completed
        self.thread_name = threading.current_thread().name
        self.end_time = time.time()
        # if we don't have a start_time, then default it to end_time (instant)
        self.start_time = start_time if start_time else self.end_time
        # Catch any other named aruments passed in
        self.__dict__.update(kwargs)

    def __str__(self) -> str:
        if self.completed:
            return f"Completed [{self.result}] (Run by {self.thread_name} in {self.end_time - self.start_time:g} seconds)"
        else:
            return f"Failed [{self.result!r}] (Run by {self.thread_name} in {self.end_time - self.start_time:g} seconds)"


def generic_dispatch(inQ: queue.Queue[Any], outQ: queue.Queue[Any] | None) -> None:
    """General purpose dispatch thread"""
    while True:
        start_time = 0.0
        # Bound before the request exists: a failure in get()/unpack must
        # not reach the handlers below with job_id unassigned
        job_id: int | None = None
        try:
            request = inQ.get()
            start_time = time.time()
            # If sent a null request, request to terminate thread
            if not request:
                break
            job_id, fn, args, kwargs = request
            result = fn(*args, **kwargs)
            if outQ:
                outQ.put((job_id, JobSummary(True, job_id, result, start_time)))
        except Exception as e:
            # Set result to the exception instead of the return value, since we don't have one
            if outQ and job_id is not None:
                outQ.put((job_id, JobSummary(False, job_id, e, start_time)))
            if job_id is None:
                # No job to report under: log and keep the worker - dying
                # here shrinks the pool silently
                logging.warning(
                    "Dispatcher received a malformed request (%s): worker continuing", e
                )
            logging.debug(traceback.format_exc())
        except BaseException as e:
            # A BaseException from a job - a plugin calling sys.exit(), most
            # often - must not retire a dispatcher thread or lose the job:
            # record it and keep the worker.
            if outQ and job_id is not None:
                outQ.put((job_id, JobSummary(False, job_id, e, start_time)))
            logging.warning("Job raised %s: worker continuing", type(e).__name__)
        finally:
            inQ.task_done()


class Dispatcher:
    """Generic threaded queue job dispatcher"""

    def __init__(self, outQ: queue.Queue[Any] | None = None, threadpool_size: int = 100) -> None:
        self.inQ: queue.Queue[Any] = queue.Queue()
        self.outQ = outQ
        self.threadpool_size = threadpool_size
        self.workers: list[threading.Thread] = []
        self.requests = 0
        self.thread_sequence = count()
        self.job_sequence = count()
        self.terminated = threading.Event()
        for _ in range(threadpool_size):
            thr = threading.Thread(
                target=generic_dispatch,
                args=(self.inQ, self.outQ),
                daemon=True,
                name=f"dispatcher-{int(next(self.thread_sequence)):d}",
            )
            thr.start()
            self.workers.append(thr)

    def submit(self, handler: Callable[..., Any], *args: Any, **kwargs: Any) -> int:
        if not callable(handler):
            raise TypeError(f"Cannot use {handler!r} as dispatch handler")
        if self.terminated.is_set():
            raise RuntimeError("Dispatcher has been terminated: Unable to submit calls")
        job_id = next(self.job_sequence)
        self.inQ.put((job_id, handler, args, kwargs))
        self.requests += 1
        return job_id

    def wait(self, timeout: float | None = None) -> bool:
        """Drain the input queue; with a timeout, give up and say so.

        The unbounded form is inQ.join(), which never returns while one
        job is stuck (an interactive password prompt, a socket with no
        timeout) - close_connections bounds the drain so one stuck worker
        cannot hold the session open at shutdown. Returns whether the
        queue drained.
        """
        if self.terminated.is_set():
            return True
        if timeout is None:
            self.inQ.join()
            self.requests = 0
            return True
        deadline = time.monotonic() + timeout
        while self.inQ.unfinished_tasks:
            if time.monotonic() >= deadline:
                return False
            # 50ms poll: Queue exposes no timed join, and the alternative
            # (a watcher thread per close) costs more than the wakeup
            time.sleep(0.05)
        self.requests = 0
        return True

    def async_results(self, timeout: float = 3) -> Iterator[Any]:
        """Poll for results - can be used as iterator"""
        if not self.outQ or self.terminated.is_set():
            # PEP 479: raise StopIteration inside a generator becomes RuntimeError.
            # A plain return ends iteration with no results, same visible behavior.
            return
        # The timeout is silence between results (not a budget for the batch):
        # it is reset every time a result arrives, exactly as one long get()
        # per result would have done.
        deadline = time.monotonic() + timeout
        while self.inQ.unfinished_tasks:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise UnfinishedJobs(self.inQ.unfinished_tasks, self.requests) from None
            try:
                # Short poll rather than one long get(): a result can arrive in
                # the window before inQ.task_done(), and a single get(timeout)
                # would then block out the entire timeout for work that already
                # finished - a phantom stall (5s at connect, 3s per command)
                # plus a spurious STALLED report on the console.
                result = self.outQ.get(timeout=min(0.1, remaining))
                yield result
                deadline = time.monotonic() + timeout
            except queue.Empty:
                if not self.inQ.unfinished_tasks:
                    break
        # Drain remainder of queue, no more waiting
        while True:
            try:
                result = self.outQ.get_nowait()
                yield result
            except queue.Empty:
                self.wait()
                break

    def terminate(self) -> None:
        """Shut the pool down: flag it, then wake each worker with a None request.

        A caller whose threads are stuck (a connection job that never
        returns) abandons this Dispatcher and constructs a fresh one: a lost
        worker prevents join()/wait() from completing, and its late result
        must not surface in a later batch's queue.
        """
        self.terminated.set()
        for _thr in self.workers:
            self.inQ.put(None)
