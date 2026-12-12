"""Calculations that may take long, in threads: meanwhile the worker answers other requests."""

import asyncio
import concurrent.futures
import contextvars
import functools
from collections.abc import Callable

from backend.ical import calendar as ical

# few: they share one processor core per worker, and checking passwords has threads of its own
_THREADS = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix='calculation')


async def run[**P, T](function: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
  """Call a function in a thread. It gets plain data only: database objects must not be used there.

  Args:
    function: What to call.
    *args: Its arguments.
    **kwargs: Its arguments.

  Returns:
    Its result.
  """
  ical.budget()  # all calculations of a request share one time limit, so it has to exist before the context is copied
  context = contextvars.copy_context()
  return await asyncio.get_running_loop().run_in_executor(_THREADS, functools.partial(context.run, function, *args, **kwargs))
