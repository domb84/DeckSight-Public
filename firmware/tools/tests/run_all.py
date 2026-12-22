#!/usr/bin/env python3
"""Run every unit test, spread over the CPU's threads.

  python3 firmware/tools/tests/run_all.py                 every test
  python3 firmware/tools/tests/run_all.py test_ocm_patch  one module (or Module.Class, several allowed)
  python3 firmware/tools/tests/run_all.py -j 4            4 workers (default: one per thread)

A test class runs in one worker, so its setUpClass (which builds firmware images) runs
once; a big class is split into chunks of CHUNK tests, each with its own setUpClass, so
it doesn't hold the whole run up. The biggest chunks start first. Exit status 0 = all passed.
"""
import argparse
import concurrent.futures
import glob
import io
import os
import sys
import time
import unittest

TESTS = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(TESTS)


def _setup_path():
    for path in (TOOLS, os.path.join(TOOLS, "bios")):
        if path not in sys.path:
            sys.path.insert(0, path)
    os.chdir(TOOLS)


def wanted(case):
    """Skip a test that an OWN_ONLY class only inherits (see test_ocm_patch.wanted)."""
    cls = type(case)
    return not (cls.__dict__.get("OWN_ONLY") and getattr(case, "_testMethodName", "") not in cls.__dict__)


def _cases(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from _cases(item)
        else:
            yield item


CHUNK = 12


def collect(selectors):
    """{group name: [test ids]}: one group per class, or per chunk of a big class."""
    _setup_path()
    modules = sorted("tests." + os.path.basename(f)[:-3] for f in glob.glob(os.path.join(TESTS, "test_*.py")))
    names = []
    for selector in selectors or modules:
        selector = selector if selector.startswith("tests.") else "tests." + selector
        names.append(selector)
    classes = {}
    for case in _cases(unittest.defaultTestLoader.loadTestsFromNames(names)):
        if not wanted(case):
            continue
        key = case.id() if isinstance(case, unittest.loader._FailedTest) else \
            f"{type(case).__module__}.{type(case).__name__}"
        classes.setdefault(key, []).append(case.id())
    groups = {}
    for key, ids in classes.items():
        if len(ids) <= CHUNK:
            groups[key] = ids
        else:
            parts = -(-len(ids) // CHUNK)
            for n in range(parts):
                groups[f"{key} ({n + 1}/{parts})"] = ids[n::parts]
    return groups


def run_group(name, ids):
    """Run one group of tests in this worker; (name, counts, report, seconds)."""
    _setup_path()
    started = time.monotonic()
    out = io.StringIO()
    sys.stdout = sys.stderr = out          # tools print while tested: keep it out of the summary
    try:
        suite = unittest.TestSuite(c for c in _cases(unittest.defaultTestLoader.loadTestsFromNames(ids))
                                   if wanted(c))
        result = unittest.TextTestRunner(stream=out, verbosity=0).run(suite)
        problems = [(t.id(), text) for t, text in result.failures + result.errors]
        counts = (result.testsRun, len(result.failures), len(result.errors), len(result.skipped))
    except Exception as error:                                  # an import error, for one
        problems, counts = [(name, repr(error))], (0, 0, 1, 0)
    finally:
        sys.stdout, sys.stderr = sys.__stdout__, sys.__stderr__
    return name, counts, problems, time.monotonic() - started


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("selectors", nargs="*", help="test modules or Module.Class (default: all)")
    parser.add_argument("-j", "--jobs", type=int, default=os.cpu_count() or 1, help="parallel workers")
    args = parser.parse_args(argv)
    groups = collect(args.selectors)
    total = sum(len(ids) for ids in groups.values())
    print(f"{total} tests in {len(groups)} groups, {args.jobs} workers")
    began, done, ran, failed, errors, skipped, problems = time.monotonic(), 0, 0, 0, 0, 0, []
    # the 8051 emulator tests are the slow ones (PanelWrites: 8 tests, ~9 min): start them first
    order = sorted(groups, key=lambda g: (".test_ocm_patch." in g, "Panel" in g, len(groups[g])), reverse=True)
    with concurrent.futures.ProcessPoolExecutor(args.jobs) as pool:
        futures = [pool.submit(run_group, n, groups[n]) for n in order]
        for future in concurrent.futures.as_completed(futures):
            name, counts, found, seconds = future.result()
            done += 1
            ran, failed, errors, skipped = ran + counts[0], failed + counts[1], errors + counts[2], skipped + counts[3]
            problems += found
            mark = "ok" if not found else f"{len(found)} FAILED"
            print(f"  [{done:3}/{len(groups)}] {name.removeprefix('tests.')}: {counts[0]} tests, "
                  f"{seconds:.0f} s, {mark}", flush=True)
    for test, text in problems:
        print(f"\n{'=' * 70}\nFAIL: {test}\n{'-' * 70}\n{text}")
    minutes = (time.monotonic() - began) / 60
    print(f"\nRan {ran} tests in {minutes:.1f} min: "
          + ("OK" if not problems else f"{failed} failures, {errors} errors")
          + (f" ({skipped} skipped)" if skipped else ""))
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
