"""One request scheduler and bounded shared CPU pool; preemption at block boundaries."""
from __future__ import annotations

from collections import deque
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from itertools import islice
import multiprocessing
import os
from pathlib import Path
import threading
import time
import uuid

from codec import (compression_jobs, read_compressed, encode_block, decode_block,
                   assemble_compressed, assemble_wav, BLOCK_HEADER)


def execute_block(operation: str, arguments: tuple) -> tuple:
    """Top-level spawn-safe worker: return real execution timestamps and PID."""
    start = time.perf_counter()
    result = encode_block(*arguments) if operation == 'compress' else decode_block(*arguments)
    return result, start, time.perf_counter(), os.getpid()


def priority_key(policy: str, arrival: float, remaining_samples: int, sequence: int) -> tuple:
    """SRPT estimates service by incomplete samples (pending plus running)."""
    return ((remaining_samples, arrival, sequence) if policy == 'SRPT' else (arrival, sequence))


@dataclass
class Request:
    request_id: str
    arrival: float
    operation: str
    source: str
    output: str
    metadata: dict
    jobs: deque
    costs: list[int]
    sequence: int
    status: str = 'queued'
    running: int = 0
    completed: int = 0
    remaining_samples: int = 0
    completion: float | None = None
    results: list = field(default_factory=list)
    stats: dict = field(default_factory=dict)
    error: str | None = None


class Scheduler:
    """Thread-safe request dispatch; never submit more blocks than worker slots."""

    def __init__(self, workers: int = 2, policy: str = 'FCFS', output_dir: str | Path = 'outputs'):
        self._validate(workers, policy)
        self.workers, self.policy = workers, policy
        self.output_dir = Path(output_dir).resolve()
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.requests: dict[str, Request] = {}
        self.events: list[dict] = []
        self._condition = threading.Condition(threading.RLock())
        self._running: dict[int, tuple] = {}
        self._closed = False
        self._pool = self._new_pool()
        self._thread = threading.Thread(target=self._dispatch, name='audio-scheduler', daemon=True)
        self._thread.start()

    @staticmethod
    def _validate(workers, policy):
        if workers not in (1, 2, 4, 8) or policy not in ('FCFS', 'SRPT'):
            raise ValueError('Workers must be 1, 2, 4 or 8; policy must be FCFS or SRPT.')

    def _new_pool(self):
        return ProcessPoolExecutor(self.workers, mp_context=multiprocessing.get_context('spawn'))

    def configure(self, workers: int, policy: str) -> None:
        """Change global settings only while idle; leave unchanged settings alone."""
        self._validate(workers, policy)
        with self._condition:
            if self._closed:
                raise RuntimeError('Scheduler is closed.')
            if (workers, policy) == (self.workers, self.policy):
                return
            if self._running or any(r.status in ('queued', 'running') for r in self.requests.values()):
                raise ValueError('System is busy; change configuration after all requests finish.')
            if workers != self.workers:
                self._pool.shutdown()
                self.workers = workers
                self._pool = self._new_pool()
            self.policy = policy

    def submit(self, source: str | Path, operation: str = 'compress', method: str = 'delta',
               q: int = 1, block_size: int = 16384) -> str:
        return self.submit_batch([dict(source=source, operation=operation, method=method,
                                       q=q, block_size=block_size)])[0]

    def submit_batch(self, specifications: list[dict]) -> list[str]:
        """Prepare all jobs then atomically register a burst before dispatch starts."""
        prepared = []
        for specification in specifications:
            arrival = time.perf_counter()
            source = str(specification['source'])
            operation = specification.get('operation', 'compress')
            if operation == 'compress':
                metadata, jobs = compression_jobs(source, specification.get('method', 'delta'),
                                                  specification.get('q', 1), specification.get('block_size', 16384))
                costs = [len(job[0]) for job in jobs]
            elif operation == 'decompress':
                metadata, blocks = read_compressed(source)
                jobs = [(block, metadata['method'], metadata['q']) for block in blocks]
                costs = [BLOCK_HEADER.unpack_from(block)[2] for block in blocks]
            else:
                raise ValueError('Operation must be compress or decompress.')
            prepared.append((arrival, source, operation, metadata, jobs, costs))
        ids = []
        with self._condition:
            if self._closed:
                raise RuntimeError('Scheduler is closed.')
            for arrival, source, operation, metadata, jobs, costs in prepared:
                request_id = uuid.uuid4().hex
                output = str(self.output_dir / (request_id + ('.sac' if operation == 'compress' else '.wav')))
                request = Request(request_id, arrival, operation, source, output, metadata,
                                  deque(enumerate(jobs)), costs, len(self.requests), remaining_samples=sum(costs))
                self.requests[request_id] = request
                ids.append(request_id)
                if not jobs:
                    self._finish(request)
            self._condition.notify_all()
        return ids

    def _finish(self, request):
        try:
            if request.operation == 'compress':
                request.stats = assemble_compressed(request.metadata, request.results, request.output)
            else:
                assemble_wav(request.metadata, request.results, request.output)
            request.status = 'completed'
        except Exception as error:
            request.status, request.error = 'failed', str(error)
        request.completion = time.perf_counter()
        request.jobs.clear()
        request.results.clear()

    def _dispatch(self):
        with self._condition:
            while True:
                for slot, (future, request_id, index, event) in list(self._running.items()):
                    if not future.done():
                        continue
                    del self._running[slot]
                    request = self.requests[request_id]
                    request.running -= 1
                    try:
                        result, start, end, pid = future.result()
                        event.update(start=start, end=end, pid=pid, status='completed')
                        if request.status != 'failed':
                            request.results.append(result)
                            request.completed += 1
                            request.remaining_samples -= request.costs[index]
                    except Exception as error:
                        event.update(end=time.perf_counter(), status='failed', error=str(error))
                        request.status, request.error = 'failed', str(error)
                        request.completion = time.perf_counter()
                        request.jobs.clear()
                        request.results.clear()
                    if request.status != 'failed' and not request.jobs and not request.running:
                        self._finish(request)
                    self._condition.notify_all()
                if self._closed and not self._running and not any(r.jobs for r in self.requests.values()):
                    return
                for slot in range(self.workers):
                    if slot in self._running:
                        continue
                    candidates = [r for r in self.requests.values() if r.jobs and r.status != 'failed']
                    if not candidates:
                        break
                    request = min(candidates, key=lambda r: priority_key(self.policy, r.arrival, r.remaining_samples, r.sequence))
                    index, arguments = request.jobs.popleft()
                    request.running += 1
                    request.status = 'running'
                    channel, block_id = (arguments[1:3] if request.operation == 'compress'
                                         else BLOCK_HEADER.unpack_from(arguments[0])[:2])
                    event = dict(request_id=request.request_id, slot=slot, block=index,
                                 channel=channel, block_id=block_id, dispatch=time.perf_counter(), status='running')
                    self.events.append(event)
                    try:
                        future = self._pool.submit(execute_block, request.operation, arguments)
                    except Exception as error:
                        request.running -= 1
                        request.status, request.error = 'failed', str(error)
                        request.completion = time.perf_counter()
                        request.jobs.clear()
                        request.results.clear()
                        event.update(status='failed', end=request.completion, error=str(error))
                        self._condition.notify_all()
                        continue
                    self._running[slot] = (future, request.request_id, index, event)
                    future.add_done_callback(self._wake)
                self._condition.wait(timeout=0.1)

    def _wake(self, _):
        with self._condition:
            self._condition.notify_all()

    def status(self, request_id: str) -> dict:
        with self._condition:
            request = self.requests[request_id]
            return dict(request_id=request_id, arrival=request.arrival, operation=request.operation,
                        source=Path(request.source).name, method=request.metadata['method'],
                        block_count=request.metadata['blocks'], pending=len(request.jobs), running=request.running,
                        completed=request.completed, remaining_samples=request.remaining_samples,
                        progress_pct=(100 * request.completed / request.metadata['blocks'] if request.metadata['blocks'] else 100.0),
                        estimated_remaining_seconds=request.remaining_samples / 100000,
                        completion=request.completion, status=request.status, error=request.error,
                        response_seconds=(request.completion - request.arrival if request.completion is not None else None),
                        output=request.output if request.status == 'completed' else None, **request.stats)

    def snapshot(self, request_ids=None, include_queue=False, queue_limit=24) -> dict:
        """Copy state under one lock; queue preview follows current dispatch priority."""
        with self._condition:
            scope = set(request_ids) if request_ids is not None else set(self.requests)
            state = dict(policy=self.policy, workers=self.workers,
                        requests=[self.status(key) for key in self.requests if key in scope],
                        worker_status=[dict(slot=slot, request_id=self._running[slot][1],
                                            block=self._running[slot][2]) if slot in self._running
                                       else dict(slot=slot, request_id=None, block=None) for slot in range(self.workers)],
                        events=[event.copy() for event in self.events if event['request_id'] in scope])
            if include_queue:
                pending = sorted((r for r in self.requests.values() if r.request_id in scope and r.jobs),
                                 key=lambda r: priority_key(self.policy, r.arrival, r.remaining_samples, r.sequence))
                queue = []
                for request in pending:
                    for index, arguments in islice(request.jobs, max(0, queue_limit - len(queue))):
                        channel, block_id = (arguments[1:3] if request.operation == 'compress'
                                             else BLOCK_HEADER.unpack_from(arguments[0])[:2])
                        queue.append(dict(request_id=request.request_id, block=index,
                                          channel=channel, block_id=block_id))
                state.update(task_queue=queue, pending_blocks=sum(len(r.jobs) for r in pending))
            return state

    def wait(self, request_id: str, timeout: float = 300) -> dict:
        deadline = time.perf_counter() + timeout
        with self._condition:
            while self.requests[request_id].status not in ('completed', 'failed'):
                remaining = deadline - time.perf_counter()
                if remaining <= 0:
                    raise TimeoutError(f'Request {request_id} is still running.')
                self._condition.wait(remaining)
            status = self.status(request_id)
            if status['status'] == 'failed':
                raise ValueError(status['error'])
            return status

    def close(self):
        """Drain accepted work before shutting down; safe to call repeatedly."""
        with self._condition:
            if self._closed:
                return
            self._closed = True
            self._condition.notify_all()
        self._thread.join()
        self._pool.shutdown(wait=True)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
