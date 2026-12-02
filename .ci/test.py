import logging
import os
import re
import subprocess
import sys
import tempfile
import time
import shutil
import json
from itertools import chain
from pathlib import Path
from typing import Tuple

from utils import Plugin, configure_git, enumerate_plugins, get_framework_working_dir

logging.basicConfig(stream=sys.stdout, level=logging.DEBUG)

global_dependencies = [
    "pytest",
    "pytest-xdist",
    "pytest-timeout",
]

pip_opts = ["-qq"]


def prepare_env(p: Plugin, workflow: str) -> Tuple[dict, tempfile.TemporaryDirectory]:
    """Returns the environment and the temporary directory object."""
    vdir = None
    env = os.environ.copy()
    directory = p.path / ".venv"

    if p.framework == "uv":
        cwd = p.details["pyproject"].parent.resolve()
        if workflow == "nightly":
            cln_path = os.environ["CLN_PATH"]
            try:
                subprocess.check_call(
                    [
                        "uv",
                        "add",
                        "--editable",
                        cln_path + "/contrib/pyln-testing",
                        cln_path + "/contrib/pyln-client",
                        cln_path + "/contrib/pyln-proto",
                    ],
                    cwd=cwd,
                )
            except:  # noqa: E722
                subprocess.check_call(
                    [
                        "uv",
                        "add",
                        "--dev",
                        "--editable",
                        cln_path + "/contrib/pyln-testing",
                        cln_path + "/contrib/pyln-client",
                        cln_path + "/contrib/pyln-proto",
                    ],
                    cwd=cwd,
                )
        else:
            pyln_version = re.sub(r"\.0(\d+)", r".\1", workflow)
            try:
                subprocess.check_call(
                    [
                        "uv",
                        "add",
                        f"pyln-testing=={pyln_version}",
                        f"pyln-client=={pyln_version}",
                        f"pyln-proto=={pyln_version}",
                    ],
                    cwd=cwd,
                )
            except:  # noqa: E722
                subprocess.check_call(
                    [
                        "uv",
                        "add",
                        "--dev",
                        f"pyln-testing=={pyln_version}",
                        f"pyln-client=={pyln_version}",
                        f"pyln-proto=={pyln_version}",
                    ],
                    cwd=cwd,
                )
    else:
        # Create a temporary directory for virtualenv
        vdir = tempfile.TemporaryDirectory()
        directory = Path(vdir.name)
        bin_path = directory / "bin"

        env.update(
            {
                # Need to customize PATH so lightningd can find the correct python3
                "PATH": f"{bin_path}:{os.environ['PATH']}",
                # Some plugins require a valid locale to be set
                "LC_ALL": "C.UTF-8",
                "LANG": "C.UTF-8",
            }
        )

        # Create the virtualenv
        subprocess.check_call(["python3", "-m", "venv", "--clear", str(directory)])

        if p.framework == "pip":
            if not prepare_env_pip(p, directory, workflow):
                raise ValueError(f"Failed to prepare pip environment for {p.name}")
        elif p.framework == "poetry":
            if not prepare_env_poetry(p, directory, workflow):
                raise ValueError(f"Failed to prepare poetry environment for {p.name}")
        elif p.framework == "generic":
            if not prepare_generic(p, directory, env, workflow):
                raise ValueError(f"Failed to prepare generic environment for {p.name}")
        else:
            raise ValueError(f"Unknown framework {p.framework}")

    setup_path = p.path / "tests" / "setup.sh"
    if os.path.exists(setup_path):
        print(f"Running setup script from {setup_path}")
        subprocess.check_call(
            ["bash", setup_path, f"TEST_DIR={directory}"],
            env=env,
            stderr=subprocess.STDOUT,
        )

    return env, vdir


def prepare_env_poetry(p: Plugin, directory: Path, workflow: str) -> bool:
    logging.info("Installing a new poetry virtualenv")

    pip3 = directory / "bin" / "pip3"
    poetry = directory / "bin" / "poetry"
    python3 = directory / "bin" / "python3"

    subprocess.check_call(["which", "python3"])

    subprocess.check_call(
        [
            pip3,
            "install",
            "-U",
            *pip_opts,
            "pip",
            "wheel",
            "poetry",
            "poetry-plugin-export",
        ],
        cwd=p.path.parent,
    )

    # Install pytest (eventually we'd want plugin authors to include
    # it in their requirements-dev.txt, but for now let's help them a
    # bit).
    subprocess.check_call(
        [pip3, "install", "-U", "-qq", *global_dependencies],
        stderr=subprocess.STDOUT,
    )

    # We run all commands in the plugin directory so poetry remembers its settings
    workdir = p.details["pyproject"].parent.resolve()

    logging.info(f"Using poetry at {poetry} ({python3}) to run tests in {workdir}")

    # Now we can proceed with the actual implementation
    logging.info(
        f"Exporting poetry {poetry} dependencies from {p.details['pyproject']}"
    )

    try:
        subprocess.check_call(
            [
                poetry,
                "export",
                "--with=dev",
                "--without-hashes",
                "-f",
                "requirements.txt",
                "--output",
                "requirements.txt",
            ],
            cwd=workdir,
        )
    except Exception as e:
        logging.info(f"Poetry export failed: {e}, trying without dev deps")
        subprocess.check_call(
            [
                poetry,
                "export",
                "--without-hashes",
                "-f",
                "requirements.txt",
                "--output",
                "requirements.txt",
            ],
            cwd=workdir,
        )

    subprocess.check_call(
        [
            pip3,
            "install",
            *pip_opts,
            "-r",
            str(workdir) + "/requirements.txt",
        ],
        stderr=subprocess.STDOUT,
    )

    if workflow == "nightly":
        install_dev_pyln_testing(pip3)
    else:
        install_pyln_testing(pip3, workflow)

    subprocess.check_call([pip3, "freeze"])
    return True


def prepare_env_pip(p: Plugin, directory: Path, workflow: str) -> bool:
    print("Installing a new pip virtualenv")
    pip_path = directory / "bin" / "pip3"

    # Now install all the requirements
    if "requirements" in p.details:
        print(f"Installing requirements from {p.details['requirements']}")
        subprocess.check_call(
            [pip_path, "install", *pip_opts, "-r", p.details["requirements"]],
            stderr=subprocess.STDOUT,
        )

    if "devrequirements" in p.details:
        print(f"Installing requirements from {p.details['devrequirements']}")
        subprocess.check_call(
            [pip_path, "install", *pip_opts, "-r", p.details["devrequirements"]],
            stderr=subprocess.STDOUT,
        )

    if workflow == "nightly":
        install_dev_pyln_testing(pip_path)
    else:
        install_pyln_testing(pip_path, workflow)

    subprocess.check_call([pip_path, "freeze"])
    return True


def prepare_generic(p: Plugin, directory: Path, env: dict, workflow: str) -> bool:
    print("Installing a new generic virtualenv")
    pip_path = directory / "bin" / "pip3"

    # Now install all the requirements
    if "requirements" in p.details:
        print(f"Installing requirements from {p.details['requirements']}")
        subprocess.check_call(
            [pip_path, "install", *pip_opts, "-r", p.details["requirements"]],
            stderr=subprocess.STDOUT,
        )

    if workflow == "nightly":
        install_dev_pyln_testing(pip_path)
    else:
        install_pyln_testing(pip_path, workflow)

    subprocess.check_call([pip_path, "freeze"])
    return True


def install_pyln_testing(pip_path, workflow: str):
    # Many plugins only implicitly depend on pyln-testing, so let's help them

    # Install pytest (eventually we'd want plugin authors to include
    # it in their requirements-dev.txt, but for now let's help them a
    # bit).
    subprocess.check_call(
        [pip_path, "install", *pip_opts, *global_dependencies],
        stderr=subprocess.STDOUT,
    )

    subprocess.check_call(
        [pip_path, "install", "-U", *pip_opts, "pip", "wheel"],
        stderr=subprocess.STDOUT,
    )

    pyln_version = re.sub(r"\.0(\d+)", r".\1", workflow)

    subprocess.check_call(
        [
            pip_path,
            "install",
            *pip_opts,
            f"pyln-client=={pyln_version}",
            f"pyln-testing=={pyln_version}",
            "MarkupSafe>=2.0",
            "itsdangerous>=2.0",
        ],
        stderr=subprocess.STDOUT,
    )


def install_dev_pyln_testing(pip_path):
    # Many plugins only implicitly depend on pyln-testing, so let's help them
    cln_path = os.environ["CLN_PATH"]

    subprocess.check_call(
        [pip_path, "install", *pip_opts, *global_dependencies],
        stderr=subprocess.STDOUT,
    )

    subprocess.check_call(
        [
            pip_path,
            "install",
            *pip_opts,
            cln_path + "/contrib/pyln-client",
            cln_path + "/contrib/pyln-testing",
        ],
        stderr=subprocess.STDOUT,
    )


DEFAULT_TESTED_PLUGIN_DURATION = 120.0
DEFAULT_GENERIC_PLUGIN_DURATION = 45.0


def eatmydata_prefix() -> list[str]:
    return ["eatmydata"] if shutil.which("eatmydata") else []


def select_balanced_group(plugins: list[Plugin], spec: str) -> list[Plugin]:
    """Select shard G of N using duration-balanced LPT bin-packing (1-indexed)."""
    try:
        group_s, count_s = spec.split("/", 1)
        group = int(group_s)
        count = int(count_s)
        if not (1 <= group <= count):
            raise ValueError
    except ValueError:
        raise ValueError(
            f"--balanced-group expects G/N with 1 <= G <= N, got {spec!r}"
        ) from None

    if count == 1 or not plugins:
        return plugins

    # Refresh periodically from CI timings.json artifacts via .ci/update_plugin_durations.py.
    dur_path = Path(__file__).with_name("plugin_durations.json")
    try:
        with open(dur_path, "r") as f:
            durations = json.load(f)
    except OSError:
        durations = {}

    def weight(p: Plugin) -> float:
        default = (
            DEFAULT_TESTED_PLUGIN_DURATION
            if p.testfiles
            else DEFAULT_GENERIC_PLUGIN_DURATION
        )
        return float(durations.get(p.name, default))

    # Longest Processing Time first (LPT) greedy bin-packing across shards.
    # Preserve original order within each shard.
    orig_pos = {p.name: pos for pos, p in enumerate(plugins)}
    weighted = sorted(
        ((weight(p), p.name, p) for p in plugins),
        key=lambda t: (-t[0], t[1]),
    )
    loads = [0.0] * count
    buckets: list[list[Plugin]] = [[] for _ in range(count)]
    for w, _, p in weighted:
        idx = min(range(count), key=lambda i: (loads[i], i))
        buckets[idx].append(p)
        loads[idx] += w

    selected = buckets[group - 1]
    selected.sort(key=lambda p: orig_pos[p.name])
    total_load = sum(loads)
    print(
        f"Shard {group}/{count}: {len(selected)} plugins "
        f"(est. {loads[group - 1]:.1f}s / {total_load:.1f}s total): "
        f"{[p.name for p in selected]}"
    )
    return selected


def run_one(p: Plugin, workflow: str, timings: dict, workers: int) -> bool:
    print("Running tests on plugin {p.name}".format(p=p))
    timings[p.name] = {}

    if not p.testfiles:
        print("No test files found, skipping plugin {p.name}".format(p=p))
        return True

    print(
        "Found {ctestfiles} test files, creating virtualenv and running tests".format(
            ctestfiles=len(p.testfiles)
        )
    )
    print("::group::{p.name}".format(p=p), flush=True)

    start_env = time.perf_counter()
    try:
        env, tmp_dir = prepare_env(p, workflow)
        timings[p.name]["env"] = time.perf_counter() - start_env
    except Exception as e:
        print(f"Error creating test environment: {e}")
        print("::endgroup::")
        timings[p.name]["env"] = time.perf_counter() - start_env
        return False

    cmd = [
        "-vvv",
        "--timeout=600",
        "--timeout-method=thread",
        "--durations=10",
        "--color=yes",
        f"-n={workers}",
    ]

    em = eatmydata_prefix()
    if p.framework == "uv":
        cmd = ["uv", "run", *em, "pytest"] + cmd
    else:
        pytest_path = shutil.which("pytest", path=env["PATH"])
        if not pytest_path:
            raise RuntimeError(f"pytest not found in PATH:{env['PATH']}")
        cmd = [*em, pytest_path] + cmd

    cwd = get_framework_working_dir(p)
    logging.info(f"Running `{' '.join(cmd)}` in directory {cwd}")
    start_tests = time.perf_counter()
    try:
        subprocess.check_call(
            cmd,
            stderr=subprocess.STDOUT,
            env=env,
            cwd=cwd,
        )
        timings[p.name]["tests"] = time.perf_counter() - start_tests
        return True
    except Exception as e:
        logging.warning(f"Error while executing: {e}")
        timings[p.name]["tests"] = time.perf_counter() - start_tests
        return False
    finally:
        print("::endgroup::", flush=True)


def prepare_reckless_env(root: Path, workflow: str) -> Path:
    reckless_testing = (
        Path(os.environ.get("GITHUB_WORKSPACE", str(root))) / ".ci" / "reckless"
    )

    print("::group::prepare-reckless-env", flush=True)
    try:
        if workflow == "nightly":
            cln_path = os.environ["CLN_PATH"]
            subprocess.check_call(
                [
                    "uv",
                    "add",
                    "--dev",
                    "--editable",
                    cln_path + "/contrib/pyln-testing",
                    cln_path + "/contrib/pyln-client",
                    cln_path + "/contrib/pyln-proto",
                ],
                cwd=reckless_testing,
            )
        else:
            pyln_version = re.sub(r"\.0(\d+)", r".\1", workflow)
            subprocess.check_call(
                [
                    "uv",
                    "add",
                    "--dev",
                    f"pyln-testing=={pyln_version}",
                    f"pyln-client=={pyln_version}",
                    f"pyln-proto=={pyln_version}",
                ],
                cwd=reckless_testing,
            )
    finally:
        print("::endgroup::", flush=True)

    return reckless_testing


def run_one_reckless(
    p: Plugin, reckless_testing: Path, root: Path, timings: dict
) -> bool:
    print("Running reckless with plugin {p.name}".format(p=p))

    print("::group::{p.name}-reckless".format(p=p), flush=True)

    env = os.environ.copy()
    env.setdefault("GITHUB_WORKSPACE", str(root))

    cmd = [
        "uv",
        "run",
        *eatmydata_prefix(),
        "pytest",
        "-vvv",
        "--timeout=600",
        "--timeout-method=thread",
        "--color=yes",
        "test_reckless.py",
        "--plugin",
        p.name,
    ]

    start_tests = time.perf_counter()
    try:
        subprocess.check_call(
            cmd,
            stderr=subprocess.STDOUT,
            env=env,
            cwd=reckless_testing,
        )
        timings[p.name]["reckless"] = time.perf_counter() - start_tests
        return True
    except Exception as e:
        logging.warning(f"Error while executing: {e}")
        timings[p.name]["reckless"] = time.perf_counter() - start_tests
        return False
    finally:
        print("::endgroup::", flush=True)


# gather data
def collect_gather_data(
    results: list, success: bool, need_testfiles: bool = True
) -> dict:
    gather_data = {}
    for t in results:
        p = t[0]
        if p.testfiles or not need_testfiles:
            if success or t[1]:
                gather_data[p.name] = "passed"
            else:
                gather_data[p.name] = "failed"
    return gather_data


def push_gather_data(data: dict, workflow: str, python_version: str, suffix: str = ""):
    print("Pushing" + (f" {suffix}" if suffix else " ") + "gather data...")
    configure_git()
    subprocess.run(["git", "fetch"])
    subprocess.run(["git", "checkout", "badges"])
    filenames_to_add = []
    for plugin_name, result in data.items():
        filename = write_gather_data_file(
            plugin_name, result, workflow, python_version, suffix
        )
        filenames_to_add.append(filename)
    output = subprocess.check_output(
        list(chain(["git", "add", "-v"], filenames_to_add))
    ).decode("utf-8")
    print(f"output from git add: {output}")
    if output != "":
        output = subprocess.check_output(
            [
                "git",
                "commit",
                "-m",
                "Update"
                + (f" {suffix}" if suffix else " ")
                + f"test result for Python{python_version} to ({workflow} workflow)",
            ]
        ).decode("utf-8")
        print(f"output from git commit: {output}")
        for _ in range(10):
            subprocess.run(["git", "pull", "--rebase"])
            output = subprocess.run(
                ["git", "push", "origin", "badges"], capture_output=True, text=True
            )
            if output.returncode == 0:
                print("Push successful")
                break
            else:
                print(
                    f"Push failed with return code {output.returncode}, retrying in 2 seconds..."
                )
                print(f"Push failure message: {output.stderr}")
                time.sleep(2)
    print("Done.")


def write_gather_data_file(
    plugin_name: str, result, workflow: str, python_version: str, suffix: str = ""
) -> str:
    _dir = (
        ".badges"
        + (f"_{suffix}" if suffix else "")
        + f"/gather_data/{workflow}/{plugin_name}"
    )
    filename = os.path.join(_dir, f"python{python_version}.txt")
    os.makedirs(_dir, exist_ok=True)
    with open(filename, "w") as file:
        print(f"Writing {filename}")
        file.write(result)

    return filename


def gather_old_failures(old_failures: list, workflow: str, suffix: str = ""):
    print("Gather old" + (f" {suffix}" if suffix else " ") + "failures...")
    configure_git()

    subprocess.run(
        ["git", "fetch", "--no-recurse-submodules", "--depth=1", "origin", "badges"],
        check=True,
    )

    directory = ".badges" + (f"_{suffix}" if suffix else "")
    listing = subprocess.run(
        ["git", "ls-tree", "--name-only", "origin/badges", f"{directory}/"],
        capture_output=True,
        text=True,
        check=True,
    )

    for file_path in listing.stdout.splitlines():
        filename = os.path.basename(file_path)
        if filename.endswith(f"_{workflow}.json"):
            plugin_name = filename.rsplit(f"_{workflow}.json", 1)[0]
            content = subprocess.check_output(
                ["git", "show", f"origin/badges:{file_path}"]
            ).decode("utf-8")
            data = json.loads(content)
            if data.get("color") == "red":
                old_failures.append(plugin_name)

    print(f"Old failures: {old_failures}")
    print("Done.")


def write_timings_file(path: str, timings: dict) -> None:
    payload = {}
    for plugin, phases in sorted(timings.items()):
        entry = {}
        total = 0.0
        for key in ("env", "tests", "reckless"):
            val = phases.get(key)
            if val is not None:
                entry[key] = round(val, 2)
                total += val
        entry["total"] = round(total, 2)
        payload[plugin] = entry

    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w") as f:
        json.dump(payload, f, indent=2)
        f.write("\n")


def write_gather_bundle(
    path: str,
    workflow: str,
    python_version: str,
    results_data: dict,
    reckless_data: dict,
) -> None:
    payload = {
        "workflow": workflow,
        "python_version": python_version,
        "results": results_data,
        "reckless": reckless_data,
    }
    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w") as f:
        json.dump(payload, f, indent=2)
        f.write("\n")


def run_all(
    workflow: str,
    python_version: str,
    update_badges: bool,
    plugin_names: list,
    balanced_group: str | None = None,
    workers: int | None = None,
    gather_out: str | None = None,
    timings_out: str | None = None,
):
    root_path = (
        subprocess.check_output(["git", "rev-parse", "--show-toplevel"])
        .decode("ASCII")
        .strip()
    )

    root = Path(root_path)

    plugins = list(enumerate_plugins(root))
    if plugin_names != []:
        plugins = [p for p in plugins if p.name in plugin_names]
        print(
            "Testing the following plugins: {names}".format(
                names=[p.name for p in plugins]
            )
        )
    else:
        print("Testing all plugins in {root}".format(root=root))

    if balanced_group:
        plugins = select_balanced_group(plugins, balanced_group)

    if workers is None:
        workers = (os.cpu_count() or 4) + 1

    timings: dict[str, dict[str, float]] = {}
    results = []
    results_reckless = []

    if plugins:
        results = [(p, run_one(p, workflow, timings, workers)) for p in plugins]
        reckless_testing = prepare_reckless_env(root, workflow)
        results_reckless = [
            (p, run_one_reckless(p, reckless_testing, root, timings)) for p in plugins
        ]
    else:
        print("No plugins assigned to this shard, skipping test execution.")

    success = all([t[1] for t in results])
    success_reckless = all([t[1] for t in results_reckless])

    print("Timings:")
    for plugin, phases in timings.items():
        env = phases.get("env")
        tests = phases.get("tests")
        reckless = phases.get("reckless")

        env_str = f"{env:9.2f}s" if env is not None else " (not run)"
        tests_str = f"{tests:9.2f}s" if tests is not None else " (not run)"
        reckless_str = f"{reckless:9.2f}s" if reckless is not None else " (not run)"

        print(f"{plugin:<35} env:{env_str}  tests:{tests_str}  reckless:{reckless_str}")

    if timings_out:
        write_timings_file(timings_out, timings)

    results_data = collect_gather_data(results, success)
    reckless_data = collect_gather_data(results_reckless, success_reckless, False)

    if gather_out:
        write_gather_bundle(
            gather_out, workflow, python_version, results_data, reckless_data
        )

    old_failures = []
    if not success and plugin_names == []:
        gather_old_failures(old_failures, workflow)

    old_failures_reckless = []
    if not success_reckless and plugin_names == []:
        gather_old_failures(old_failures_reckless, workflow, "reckless")

    if update_badges and not gather_out:
        # restore the pyproject.toml and uv.lock changes from adding the
        # CLN specific pyln versions so we can switch branches
        subprocess.run(["git", "reset", "--hard"], check=True)
        push_gather_data(results_data, workflow, python_version)
        push_gather_data(reckless_data, workflow, python_version, "reckless")

    if not success or not success_reckless:
        print("The following tests failed:")
        has_new_failure = False
        for t in filter(lambda t: not t[1], results):
            if t[0].name not in old_failures:
                has_new_failure = True
            print(" - {p.name} ({p.path})".format(p=t[0]))
        print("The following reckless tests failed:")
        has_new_failure_reckless = False
        for t in filter(lambda t: not t[1], results_reckless):
            if t[0].name not in old_failures_reckless:
                has_new_failure_reckless = True
            print(" - {p.name}-reckless ({p.path})".format(p=t[0]))
        if has_new_failure or has_new_failure_reckless:
            sys.exit(1)
    else:
        print("All tests passed.")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Plugins test script")
    parser.add_argument("workflow", type=str, help="Name of the GitHub workflow")
    parser.add_argument("python_version", type=str, help="Python version")
    parser.add_argument(
        "--update-badges",
        action="store_true",
        help="Whether badges data should be pushed directly to the badges branch",
    )
    parser.add_argument(
        "--balanced-group",
        type=str,
        default=None,
        help="Run shard G of N using duration-balanced LPT bin-packing (format: G/N, 1-indexed)",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=None,
        help="Number of pytest-xdist workers per plugin (default: nproc + 1)",
    )
    parser.add_argument(
        "--gather-out",
        type=str,
        default=None,
        help="Write badge gather data JSON to this path instead of pushing to badges branch",
    )
    parser.add_argument(
        "--timings-out",
        type=str,
        default=None,
        help="Write measured per-plugin timings JSON to this path",
    )
    parser.add_argument("plugins", nargs="*", default=[], help="List of plugins")
    args = parser.parse_intermixed_args()

    run_all(
        args.workflow,
        args.python_version,
        args.update_badges,
        args.plugins,
        balanced_group=args.balanced_group,
        workers=args.workers,
        gather_out=args.gather_out,
        timings_out=args.timings_out,
    )
