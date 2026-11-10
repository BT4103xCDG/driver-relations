"""Full interaction timings, without logging driver data, SQL text or credentials."""
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from functools import wraps
import hashlib
import json
import os
from pathlib import Path
import threading
import time

_ACTIVE=ContextVar('dr13_interaction_trace',default=None)
_LOG_LOCK=threading.Lock()


class Interaction:
    def __init__(self):
        self.started=time.perf_counter()
        self.context={}
        self.steps=[]
        self.queries=[]
        self.stack=[]
    def identify(self,**values):
        self.context.update(values)


@contextmanager
def trace_page(path=None):
    trace=Interaction()
    token=_ACTIVE.set(trace)
    status='completed'
    try:
        yield trace
    except BaseException as error:
        # Streamlit stop/rerun exceptions are control flow, not failed actions.
        status=type(error).__name__
        raise
    finally:
        report={'at':datetime.now().astimezone().isoformat(),'context':trace.context,
                'total_seconds':round(time.perf_counter()-trace.started,4),
                'database_seconds':round(sum(q['seconds'] for q in trace.queries if not q['cached']),4),
                'database_requests':sum(not q['cached'] for q in trace.queries),
                'status':status,'steps':trace.steps,'queries':trace.queries}
        _ACTIVE.reset(token)
        target=Path(path or os.environ.get('DR13_TIMING_LOG',str(Path(__file__).resolve().parents[3]/'work'/'ui_performance.jsonl')))
        try:
            with _LOG_LOCK:
                target.parent.mkdir(parents=True,exist_ok=True)
                if target.exists() and target.stat().st_size>5_000_000:
                    target.replace(target.with_suffix('.previous.jsonl'))
                with target.open('a') as stream:
                    stream.write(json.dumps(report)+'\n')
        except OSError:
            pass  # Diagnostics must never stop an officer action or page load.
        print(f"DR13 timing | {trace.context.get('tab','startup')} | total {report['total_seconds']:.2f}s | database {report['database_seconds']:.2f}s | {report['database_requests']} statements | {status}",flush=True)


def traced_call(label,function):
    @wraps(function)
    def wrapped(*args,**kwargs):
        trace=_ACTIVE.get()
        if trace is None:
            return function(*args,**kwargs)
        started=time.perf_counter()
        trace.stack.append(label)
        try:
            return function(*args,**kwargs)
        finally:
            trace.stack.pop()
            trace.steps.append({'step':label,'seconds':round(time.perf_counter()-started,4)})
    return wrapped


def trace_query(function):
    @wraps(function)
    def wrapped(self,sql,*args,**kwargs):
        trace=_ACTIVE.get()
        if trace is None:
            return function(self,sql,*args,**kwargs)
        start=time.perf_counter()
        hit=self.read_cache.get(sql)
        read=sql.lstrip().upper().startswith(('SELECT','SHOW')) and '_write_lock' not in sql
        cached=bool(read and not kwargs.get('parameters') and not kwargs.get('fresh',False) and hit and time.monotonic()-hit[0]<self.cache_seconds)
        outcome='OK'
        try:
            return function(self,sql,*args,**kwargs)
        except BaseException:
            outcome='ERROR'
            raise
        finally:
            trace.queries.append({'query_id':hashlib.sha256(sql.encode()).hexdigest()[:12],
                                  'operation':sql.lstrip().split(None,1)[0].upper(),
                                  'step':trace.stack[-1] if trace.stack else 'page rendering',
                                  'seconds':round(time.perf_counter()-start,4),'cached':cached,'status':outcome})
    return wrapped
