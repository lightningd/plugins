import json
import os
import subprocess
import time
from pathlib import Path

from utils import configure_git, enumerate_plugins


def update_and_commit_badge(
    plugin_name: str, passed: bool, workflow: str, has_tests: bool, suffix: str = ""
) -> bool:
    json_data = {"schemaVersion": 1, "label": "", "message": "✔", "color": "green"}
    if not passed:
        json_data.update({"message": "✗", "color": "red"})
    if not has_tests:
        json_data.update({"message": "?", "color": "orange"})

    filename = os.path.join(
        ".badges" + (f"_{suffix}" if suffix else ""), f"{plugin_name}_{workflow}.json"
    )
    os.makedirs(os.path.dirname(filename), exist_ok=True)
    with open(filename, "w") as file:
        file.write(json.dumps(json_data))

    output = subprocess.check_output(["git", "add", "-v", filename]).decode("utf-8")
    if output != "":
        subprocess.run(
            [
                "git",
                "commit",
                "-m",
                f"Update {plugin_name} badge to {'passed' if passed else 'failed'} ({workflow})",
            ]
        )
        return True
    return False


def cleanup_old_results(plugin_name: str, file: Path) -> bool:
    os.remove(file)
    print(
        f"Removed deprecated result {file.name} for {plugin_name}, we no longer test for this version!"
    )
    subprocess.run(["git", "add", "-v", file])
    subprocess.run(
        [
            "git",
            "commit",
            "-m",
            f"Remove deprecated result {file.name}",
        ]
    )
    return True


def check_wanted_result(result_file: str, python_versions_tested: list) -> bool:
    for version in python_versions_tested:
        if version in result_file:
            return True
    return False


def load_gather_bundles(gather_dir: str, workflow: str) -> list[dict]:
    bundles: list[dict] = []
    root = Path(gather_dir)
    if not root.exists():
        print(
            f"Gather directory {gather_dir} does not exist; skipping artifact import."
        )
        return bundles

    for path in sorted(root.rglob("gather-data.json")):
        with open(path, "r") as f:
            bundle = json.load(f)
        if bundle.get("workflow") == workflow:
            bundles.append(bundle)
        else:
            print(
                f"Skipping {path} (workflow {bundle.get('workflow')!r} != {workflow!r})"
            )
    print(f"Loaded {len(bundles)} gather bundle(s) from {gather_dir}")
    return bundles


def apply_gather_bundles(bundles: list[dict], workflow: str) -> bool:
    if not bundles:
        return False

    filenames_to_add: list[str] = []
    for bundle in bundles:
        python_version = bundle["python_version"]
        for key, suffix in (("results", ""), ("reckless", "reckless")):
            for plugin_name, result in bundle.get(key, {}).items():
                _dir = (
                    ".badges"
                    + (f"_{suffix}" if suffix else "")
                    + f"/gather_data/{workflow}/{plugin_name}"
                )
                filename = os.path.join(_dir, f"python{python_version}.txt")
                os.makedirs(_dir, exist_ok=True)
                with open(filename, "w") as file:
                    print(f"Writing {filename}: {result}")
                    file.write(result)
                filenames_to_add.append(filename)

    if not filenames_to_add:
        return False

    subprocess.run(["git", "add", *filenames_to_add], check=True)
    diff = subprocess.run(["git", "diff", "--cached", "--quiet"], check=False)
    if diff.returncode != 0:
        subprocess.run(
            [
                "git",
                "commit",
                "-m",
                f"Update test gather data ({workflow} workflow)",
            ],
            check=True,
        )
        return True
    return False


def update_badges_for_suffix(
    plugins: list, workflow: str, python_versions_tested: list, suffix: str = ""
) -> bool:
    print("Updating" + (f" {suffix}" if suffix else " ") + "badges data...")
    any_changes = False
    for plugin in plugins:
        results = []
        _dir = (
            ".badges"
            + (f"_{suffix}" if suffix else "")
            + f"/gather_data/{workflow}/{plugin.name}"
        )
        if os.path.exists(_dir):
            for child in Path(_dir).iterdir():
                if not check_wanted_result(child.name, python_versions_tested):
                    any_changes |= cleanup_old_results(plugin.name, child)
                    continue
                result = child.read_text().strip()
                results.append(result)
                print(f"Results for {child}: {result}")

            passed = False
            if (
                len(set(results)) == 1
                and results[0] == "passed"
                and len(results) == len(python_versions_tested)
            ):
                passed = True
            any_changes |= update_and_commit_badge(
                plugin.name, passed, workflow, True, suffix
            )
        else:
            any_changes |= update_and_commit_badge(
                plugin.name, False, workflow, False, suffix
            )
    return any_changes


def push_badges_data(
    workflow: str,
    python_versions_tested: list,
    gather_dir: str | None = None,
):
    configure_git()

    root_path = (
        subprocess.check_output(["git", "rev-parse", "--show-toplevel"])
        .decode("ASCII")
        .strip()
    )
    plugins = list(enumerate_plugins(Path(root_path)))
    bundles = load_gather_bundles(gather_dir, workflow) if gather_dir else []

    subprocess.run(
        ["git", "fetch", "--no-recurse-submodules", "origin", "badges"], check=True
    )
    subprocess.run(["git", "checkout", "badges"], check=True)
    subprocess.run(["git", "pull", "--no-recurse-submodules"], check=True)

    any_changes = False
    any_changes |= apply_gather_bundles(bundles, workflow)
    any_changes |= update_badges_for_suffix(plugins, workflow, python_versions_tested)
    any_changes |= update_badges_for_suffix(
        plugins, workflow, python_versions_tested, "reckless"
    )

    if any_changes:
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


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Plugins completion script")
    parser.add_argument("workflow", type=str, help="Name of the GitHub workflow")
    parser.add_argument(
        "python_versions_tested",
        nargs="*",
        type=str,
        default=[],
        help="Python versions tested",
    )
    parser.add_argument(
        "--gather-dir",
        type=str,
        default=None,
        help="Directory containing shard gather-data.json artifacts",
    )
    args = parser.parse_intermixed_args()

    push_badges_data(args.workflow, args.python_versions_tested, args.gather_dir)
