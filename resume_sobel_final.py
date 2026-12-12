import argparse
import csv
import fcntl
import hashlib
import json
import sys
import tempfile
from collections import Counter
from pathlib import Path

import run_project as runner


# reads the result records saved by the original benchmark runner
def rows(path):
    with path.open(newline="") as stream:
        return list(csv.DictReader(stream))


# checks a saved warning snapshot without taking a new measurement
def clean(path):
    return path.is_file() and "throttled=0x0" in path.read_text().splitlines()


# verifies every original timing entry before retaining the timing comparison
def validate_timings(folder, configs, repeats, iterations, expected):
    samples = rows(folder / "timing_samples.csv")
    seen = Counter()
    for sample in samples:
        version, threads, run = sample["version"], int(sample["threads"]), int(sample["run"])
        seen[version, threads, run] += 1
        label = f"timing_{version}_{threads}t_run{run}"
        if not all(clean(folder / f"{label}_{when}.txt") for when in ("before", "after")):
            raise RuntimeError(f"Cannot retain timing {label}: missing clean power/thermal records.")
        runner.check_measurement({"complete": sample["complete"] == "True",
                                  "iterations": int(sample["iterations"]),
                                  "elapsed_ms": float(sample["elapsed_ms"]),
                                  "checksum": sample["checksum"]}, expected, iterations, 2000)
    needed = Counter((version, threads, run) for version, threads in configs for run in range(1, repeats + 1))
    if seen != needed:
        raise RuntimeError("The original timing stage is incomplete. No recovered timings were published.")


# identifies a counter block that completed with clean flags and all raw logs
def reusable(folder, version, threads, repeats):
    key = f"{version}_{threads}t"
    return (all(clean(folder / f"perf_{key}_{when}.txt") for when in ("before", "after"))
            and all((folder / "perf" / f"{key}_{group}_{run}.txt").is_file()
                    for group in ("work", "cache", "cpu") for run in range(1, repeats + 1)))


# creates a new attempt folder without overwriting evidence from a failed attempt
def new_attempt(folder, key):
    return Path(tempfile.mkdtemp(prefix=key + "_", dir=folder))


# records selected evidence locations and only reruns missing or invalid blocks
def recover(original, output, all_counters):
    root = Path(__file__).resolve().parent
    executable = root / "sobel_final"
    settings = json.loads((original / "settings.json").read_text())
    selection = json.loads((original / "final_selection.json").read_text())
    if settings["smoke"] or selection["smoke_only"] or settings["runs"] < 5:
        raise RuntimeError("Recovery requires a formal run that completed its timing stage.")
    for path in [executable, root / "run_project.py"]:
        if hashlib.sha256(path.read_bytes()).hexdigest() != settings["hashes"][path.name]:
            raise RuntimeError("The benchmark or runner differs from the original run: " + path.name)
    image = original / "input.png"
    if hashlib.sha256(image.read_bytes()).hexdigest() != (original / "input_sha256.txt").read_text().split()[0]:
        raise RuntimeError("The extracted benchmark image changed.")
    counts = [int(value) for value in settings["threads"].split(",")]
    configs = [("reference", 1), ("buffered", 1)]
    configs += [(version, count) for version in ("bands", "persistent") for count in counts]
    checks = rows(original / "correctness.csv")
    hashes = {row["reference_checksum"] for row in checks}
    if len(hashes) != 1 or {(row["version"], int(row["threads"])) for row in checks} != set(configs):
        raise RuntimeError("Missing original correctness evidence.")
    expected = hashes.pop()
    if any(row["pass"] != "True" or row["checksum"] != expected or int(row["differing_pixels"]) for row in checks):
        raise RuntimeError("Original correctness checks did not all pass.")
    iterations = int((original / "iterations.txt").read_text())
    repeats = settings["runs"]
    validate_timings(original, configs, repeats, iterations, expected)
    initial = (original / "initial_before.txt").read_text()
    baseline = float(next(line for line in initial.splitlines() if line.startswith("temp=")).split("=", 1)[1].split("'", 1)[0])
    if not clean(original / "initial_before.txt"):
        raise RuntimeError("Original benchmark did not start with clean warning flags.")
    video = Path(settings["video"])
    if video.stat().st_size != settings["video_bytes"]:
        raise RuntimeError("The video file size differs from the original run.")
    print(f"Keeping {repeats} validated timings for each of {len(configs)} configurations.", flush=True)
    before = runner.condition(output, "recovery_start")
    if before["flags"] != 0:
        raise RuntimeError("Start recovery after correcting the cause and confirming throttled=0x0. A clean reboot after the fix clears historical bits.")
    fixed = 4 if 4 in counts else counts[-1]
    requested = [("reference", 1), ("buffered", 1), ("bands", fixed), ("persistent", fixed)]
    selected = (selection["version"], selection["threads"])
    if selected not in requested:
        requested.append(selected)
    evidence = []
    for version, threads in requested:
        key = f"{version}_{threads}t"
        if not all_counters and reusable(original, version, threads, repeats):
            folder = original
        else:
            folder = next((path for path in sorted(output.glob(key + "_*")) if (path / "valid.txt").is_file()), None)
            if folder is None:
                folder = new_attempt(output, key)
                runner.collect_counters(folder, executable, image, [(version, threads)], iterations, expected, repeats, baseline, False)
                if not clean(folder / f"perf_{key}_after.txt"):
                    raise RuntimeError("Counter block lacks a clean completion record; inspect " + str(folder))
                (folder / "valid.txt").write_text("Counter attempts completed with clean warning flags. Check availability files for unsupported events.\n")
        print(f"Counters {key}: {folder}", flush=True)
        evidence.append({"version": version, "threads": threads, "folder": str(folder)})
        runner.write_csv(output / "counter_locations.csv", ["version", "threads", "folder"], evidence)
    folder = new_attempt(output, "video")
    before = runner.before_run(folder, "video", baseline, False)
    result, _ = runner.invoke([str(executable), "--mode", "video", "--input", str(video),
                               "--version", selected[0], "--threads", str(selected[1]), "--seconds",
                               str(max(300, settings["video_seconds"])), "--output", str(folder / "final_video_edge.png")],
                              folder / "video.txt", live=True)
    after = runner.after_run(folder, "video", before, False)
    if not result["complete"] or not result["last_frame_pass"] or after["flags"] != 0:
        raise RuntimeError("The video run was invalid or incomplete.")
    if not result["video_ended"] and result["wall_ms"] < 300000:
        raise RuntimeError("The video run did not reach five minutes or EOF.")
    result["evidence_folder"] = str(folder)
    (output / "video_result.json").write_text(json.dumps(result, indent=2) + "\n")
    (output / "status.txt").write_text("RECOVERY COMPLETE\nOriginal timings: " + str(original) + "\n")
    print(f"Processing FPS: {result['processing_fps']:.3f}; end-to-end FPS: {result['end_to_end_fps']:.3f}", flush=True)


# accepts the original run and a separate recovery location
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--original", default="results/run01")
    parser.add_argument("--output", default="results/recovery01")
    parser.add_argument("--all-counters", action="store_true", help="Start a new evidence folder when changing the hardware setup.")
    args = parser.parse_args()
    original = Path(args.original).resolve()
    output = Path(args.output).resolve()
    if original == output or original in output.parents or output in original.parents:
        raise RuntimeError("Use a separate recovery folder outside the original run.")
    output.mkdir(parents=True, exist_ok=True)
    with (output / "recovery.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        record = output / "recovery_settings.json"
        settings = {"original": str(original), "all_counters": args.all_counters}
        if record.exists() and json.loads(record.read_text()) != settings:
            raise RuntimeError("Use a new recovery folder when changing recovery settings.")
        if (output / "video_result.json").exists():
            print("Recovery already completed: " + str(output))
            return
        record.write_text(json.dumps(settings, indent=2) + "\n")
        (output / "status.txt").write_text("RECOVERY INCOMPLETE\n")
        recover(original, output, args.all_counters)


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError, KeyError, StopIteration, KeyboardInterrupt) as error:
        print("Error: " + str(error), file=sys.stderr)
        sys.exit(1)
