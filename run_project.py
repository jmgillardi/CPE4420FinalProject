import argparse
import csv
import hashlib
import json
import math
import platform
import shlex
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path


# executes a short system command and returns output for the evidence files
def system_command(args):
    try:
        result = subprocess.run(args, text=True, capture_output=True, check=False)
        return result.stdout + result.stderr
    except OSError as error:
        return str(error) + "\n"


# writes parallel records with a fixed csv header
def write_csv(path, headers, rows):
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=headers, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


# records temperature and throttling without changing system settings
def condition(folder, label):
    text = system_command(["vcgencmd", "measure_temp"]) + system_command(["vcgencmd", "get_throttled"])
    (folder / (label + ".txt")).write_text(text)
    temp = None
    flags = None
    for line in text.splitlines():
        if line.startswith("temp="):
            temp = float(line.split("=", 1)[1].split("'", 1)[0])
        elif line.startswith("throttled="):
            flags = int(line.split("=", 1)[1], 16)
    return {"temperature_c": temp, "flags": flags, "record": label}


# waits for a comparable starting temperature and rejects current power or thermal warnings
def before_run(folder, label, baseline, smoke):
    for attempt in range(61):
        current = condition(folder, label + ("_waiting_" + str(attempt) if attempt else "_before"))
        if current["flags"] is None or current["temperature_c"] is None:
            if smoke:
                return current
            raise RuntimeError("Cannot read Pi temperature/throttling. Check vcgencmd before formal collection.")
        if current["flags"] & 0xF:
            raise RuntimeError("Current power or throttling warning. Correct it before collecting measurements.")
        target = min(75.0, baseline + 5) if baseline is not None else 75.0
        if current["temperature_c"] <= target:
            if attempt:
                (folder / (label + "_before.txt")).write_text((folder / (current["record"] + ".txt")).read_text())
                current["record"] = label + "_before"
            return current
        if attempt == 60:
            raise RuntimeError("The Pi did not cool within ten minutes. Keep the logs and check cooling.")
        print(f"Cooling: {current['temperature_c']:.1f} C; target <= {target:.1f} C. Checking again in 10 seconds.", flush=True)
        time.sleep(10)


# rejects new warning bits and retains before and after evidence for each command
def after_run(folder, label, before, smoke):
    after = condition(folder, label + "_after")
    if before["flags"] is None or after["flags"] is None:
        if smoke:
            return after
        raise RuntimeError("Power or thermal status was unavailable after a measurement.")
    new_history = (after["flags"] & 0xF0000) & ~(before["flags"] & 0xF0000)
    if after["flags"] & 0xF or new_history:
        raise RuntimeError("A new power/throttling warning invalidates this run. Keep the logs, correct the issue, and repeat in a new folder.")
    return after


# runs the executable and keeps the exact command and complete combined output
def invoke(args, log, allow_failure=False, live=False):
    print("$ " + shlex.join(args), flush=True)
    lines = []
    with log.open("w") as stream:
        stream.write("$ " + shlex.join(args) + "\n")
        stream.flush()
        with subprocess.Popen(args, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as process:
            try:
                for line in process.stdout:
                    lines.append(line)
                    stream.write(line)
                    stream.flush()
                    if live:
                        print(line, end="", flush=True)
                code = process.wait()
            except KeyboardInterrupt:
                process.terminate()
                for line in process.stdout:
                    lines.append(line)
                    stream.write(line)
                process.wait()
                raise RuntimeError("Interrupted. Partial evidence was retained; this is not a complete measurement set.")
    result = None
    for line in lines:
        if line.startswith("RESULT "):
            result = json.loads(line[7:])
    if code != 0 and not allow_failure:
        raise RuntimeError("Command failed; see " + str(log))
    if not allow_failure and result is None:
        raise RuntimeError("No RESULT record; see " + str(log))
    return result, code


# saves source files, exact flags, hardware information, and input identification
def save_setup(root, folder, args):
    parts = []
    for cmd in [["uname", "-a"], ["lscpu"], ["g++", "--version"], ["pkg-config", "--modversion", "opencv4"], ["perf", "--version"]]:
        parts.append("$ " + shlex.join(cmd) + "\n" + system_command(cmd))
    for path in [Path("/etc/os-release"), Path("/proc/sys/kernel/perf_event_paranoid"),
                 Path("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor")]:
        if path.exists():
            parts.append(str(path) + "\n" + path.read_text())
    (folder / "system.txt").write_text("\n".join(parts))
    (folder / "perf_list.txt").write_text(system_command(["perf", "list"]))
    (folder / "build_commands.txt").write_text(system_command(["make", "-B", "-n", "-C", str(root)]))
    sources = folder / "source_snapshot"
    sources.mkdir()
    settings = vars(args).copy()
    settings["hashes"] = {}
    for name in ["main.cpp", "Makefile", "run_project.py", "README.txt", "HYPOTHESES.txt", "tests.py"]:
        path = root / name
        shutil.copyfile(path, sources / name)
        settings["hashes"][name] = hashlib.sha256(path.read_bytes()).hexdigest()
    settings["hashes"]["sobel_final"] = hashlib.sha256((root / "sobel_final").read_bytes()).hexdigest()
    video = Path(args.video).resolve()
    settings["video"] = str(video)
    settings["video_bytes"] = video.stat().st_size
    (folder / "settings.json").write_text(json.dumps(settings, indent=2) + "\n")
    shutil.copyfile(root / "HYPOTHESES.txt", folder / "hypotheses_before_measurement.txt")


# builds the common command for one implementation and runtime thread count
def benchmark_command(executable, image, version, threads, iterations):
    return [str(executable), "--mode", "benchmark", "--input", str(image), "--version", version,
            "--threads", str(threads), "--iterations", str(iterations)]


# verifies a completed benchmark has the correct hash and enough measured processing time
def check_measurement(result, expected, iterations, minimum):
    if result is None or not result.get("complete") or result.get("iterations") != iterations:
        raise RuntimeError("Incomplete benchmark invocation.")
    if result.get("checksum") != expected:
        raise RuntimeError("Benchmark checksum differs from the validated reference.")
    if not math.isfinite(result["elapsed_ms"]) or result["elapsed_ms"] < minimum:
        raise RuntimeError("Measured processing duration was below the required limit. Increase --iterations and repeat in a new output folder.")


# summarizes five independent primary timings and records empirical final selection
def summarize(folder, samples, configs, iterations, smoke):
    reference = statistics.median(row["ms_per_frame"] for row in samples if row["version"] == "reference")
    rows = []
    for version, threads in configs:
        values = [row["ms_per_frame"] for row in samples if row["version"] == version and row["threads"] == threads]
        median = statistics.median(values)
        row = {"version": version, "threads": threads, "runs": len(values), "iterations_per_run": iterations,
               "median_ms_per_frame": median, "min_ms_per_frame": min(values), "max_ms_per_frame": max(values),
               "range_ms_per_frame": max(values) - min(values), "speedup_vs_reference": reference / median}
        rows.append(row)
    write_csv(folder / "timing_summary.csv", list(rows[0]), rows)
    memory = []
    for version, threads in configs:
        value = next(row for row in samples if row["version"] == version and row["threads"] == threads)
        memory.append({key: value[key] for key in ["version", "threads", "gray_buffer_bytes",
                       "gray_pixels_per_iteration", "halo_gray_pixels_per_iteration"]})
    write_csv(folder / "memory.csv", list(memory[0]), memory)
    best = min(rows, key=lambda row: row["median_ms_per_frame"])
    selection = {"version": best["version"], "threads": best["threads"], "smoke_only": smoke,
                 "basis": "Lowest median processing time among validated measured configurations.",
                 "median_ms_per_frame": best["median_ms_per_frame"], "speedup_vs_reference": best["speedup_vs_reference"]}
    (folder / "final_selection.json").write_text(json.dumps(selection, indent=2) + "\n")
    text = ["FINAL PROJECT TIMING RESULTS" + (" - SMOKE TEST ONLY" if smoke else ""),
            "Processing-only steady_clock times; decoding and checksum are excluded.",
            "Reference is the direct serial three-row streaming implementation.",
            f"Common iterations: {iterations}; independent runs/configuration: {rows[0]['runs']}", "",
            "Version       Threads   Median ms/frame   Min       Max       Speedup"]
    for row in rows:
        text.append(f"{row['version']:<13} {row['threads']:>3}       {row['median_ms_per_frame']:>10.3f}   "
                    f"{row['min_ms_per_frame']:>8.3f} {row['max_ms_per_frame']:>8.3f}  {row['speedup_vs_reference']:>7.3f}x")
    text += ["", "Measured selection: " + selection["version"] + ", " + str(selection["threads"]) + " threads.",
             "Use full per-command logs and counter data when interpreting the recommendation."]
    (folder / "summary.txt").write_text("\n".join(text) + "\n")
    print("\n".join(text), flush=True)
    return selection


# reads perf csv while preserving unsupported events, unit labels, and counter active percentages
def parse_counters(path, version, threads, run, group, iterations):
    rows = []
    if not path.exists():
        return rows
    with path.open(newline="") as stream:
        for fields in csv.reader(stream, delimiter=";"):
            if len(fields) < 3 or fields[0].lstrip().startswith("#"):
                continue
            raw, unit, event = (value.strip() for value in fields[:3])
            if not event or event not in {"cycles:u", "instructions:u", "cache-references:u", "cache-misses:u", "task-clock", "task-clock:u"}:
                continue
            value = None
            try:
                value = float(raw.replace(",", ""))
            except ValueError:
                pass
            active = None
            if len(fields) >= 5:
                try:
                    active = float(fields[4].strip().rstrip("%"))
                except ValueError:
                    pass
            rows.append({"version": version, "threads": threads, "run": run, "set": group, "event": event,
                         "count": value if value is not None else "", "raw_value": raw, "unit": unit or "unspecified",
                         "count_per_frame": value / iterations if value is not None else "",
                         "active_percent": active if active is not None else "",
                         "status": "supported" if value is not None else raw})
    return rows


# collects small counter sets with full raw evidence for the reference and architecture comparisons
def collect_counters(folder, executable, image, configs, iterations, expected, repeats, baseline, smoke):
    counter_dir = folder / "perf"
    counter_dir.mkdir()
    if shutil.which("perf") is None:
        (counter_dir / "unavailable.txt").write_text("perf executable not found. Counter attempts could not run.\n")
        return
    groups = [("work", "cycles:u,instructions:u"), ("cache", "cache-references:u,cache-misses:u"), ("cpu", "task-clock")]
    records = []
    availability = []
    for version, threads in configs:
        key = version + "_" + str(threads) + "t"
        before = before_run(folder, "perf_" + key, baseline, smoke)
        warm, _ = invoke(benchmark_command(executable, image, version, threads, iterations), counter_dir / (key + "_warmup.txt"))
        check_measurement(warm, expected, iterations, 0)
        for group, events in groups:
            for run in range(1, repeats + 1):
                label = f"{key}_{group}_{run}"
                raw = counter_dir / (label + ".csv")
                cmd = ["perf", "stat", "--no-big-num", "-x", ";", "-o", str(raw), "-e", events, "--"]
                cmd += benchmark_command(executable, image, version, threads, iterations)
                result, code = invoke(cmd, counter_dir / (label + ".txt"), allow_failure=True)
                parsed = parse_counters(raw, version, threads, run, group, iterations)
                if any(row["count"] != "" and row["active_percent"] != "" and row["active_percent"] < 95 for row in parsed):
                    raise RuntimeError("Counter multiplexing below 95 percent. Split that event set and repeat; see " + str(raw))
                records += parsed
                if result is not None:
                    check_measurement(result, expected, iterations, 0 if smoke else 2000)
                if code != 0 or not parsed or any(row["count"] == "" for row in parsed):
                    availability.append({"version": version, "threads": threads, "set": group, "run": run,
                                         "exit_code": code, "note": "Inspect raw perf output; unavailable/denied events are N/A, never zero."})
                if result is None:
                    break
        after_run(folder, "perf_" + key, before, smoke)
        if records:
            write_csv(folder / "counter_samples.csv", list(records[0]), records)
    if availability:
        write_csv(folder / "counter_availability.csv", list(availability[0]), availability)
    summaries = []
    for version, threads in configs:
        for event in ["cycles:u", "instructions:u", "cache-references:u", "cache-misses:u", "task-clock", "task-clock:u"]:
            values = [row for row in records if row["version"] == version and row["threads"] == threads and row["event"] == event]
            if values:
                valid = [row for row in values if row["count"] != ""]
                units = {row["unit"] for row in valid}
                summaries.append({"version": version, "threads": threads, "event": event, "valid_runs": len(valid),
                                  "median_count_per_frame": statistics.median(row["count_per_frame"] for row in valid) if valid else "N/A",
                                  "unit": next(iter(units)) if len(units) == 1 else "N/A"})
    if summaries:
        write_csv(folder / "counter_summary.csv", list(summaries[0]), summaries)
    derived = []
    for version, threads in configs:
        for run in range(1, repeats + 1):
            work = {row["event"]: row["count"] for row in records if row["version"] == version and
                    row["threads"] == threads and row["run"] == run and row["set"] == "work" and row["count"] != ""}
            cache = {row["event"]: row["count"] for row in records if row["version"] == version and
                     row["threads"] == threads and row["run"] == run and row["set"] == "cache" and row["count"] != ""}
            ipc = (work["instructions:u"] / work["cycles:u"] if work.get("cycles:u", 0) and "instructions:u" in work else "N/A")
            miss = (100 * cache["cache-misses:u"] / cache["cache-references:u"]
                    if cache.get("cache-references:u", 0) and "cache-misses:u" in cache else "N/A")
            derived.append({"version": version, "threads": threads, "run": run,
                            "ipc_from_work_set": ipc, "cache_miss_percent_from_cache_set": miss})
    if derived:
        write_csv(folder / "counter_derived.csv", list(derived[0]), derived)


# runs correctness checks, controlled timing, hardware counters, and the final video measurement
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--video", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--frame", type=int, default=300)
    parser.add_argument("--iterations", type=int, default=100)
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--threads", default="1,2,3,4,8")
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--skip-perf", action="store_true")
    parser.add_argument("--skip-video", action="store_true")
    parser.add_argument("--video-seconds", type=int, default=300)
    args = parser.parse_args()
    if args.frame < 0 or args.iterations < 1 or args.runs < 1 or args.video_seconds < 1:
        parser.error("Invalid frame, iteration count, repetitions, or video duration.")
    if not args.smoke and (args.runs < 5 or args.video_seconds < 300):
        parser.error("Formal collection requires at least five runs and video-seconds >= 300.")
    counts = [int(value) for value in args.threads.split(",")]
    if not counts or len(set(counts)) != len(counts) or any(value < 1 or value > 64 for value in counts):
        parser.error("Thread counts must be distinct integers from 1 to 64.")
    model_path = Path("/proc/device-tree/model")
    model = model_path.read_text().rstrip("\x00") if model_path.exists() else ""
    if not args.smoke and "Raspberry Pi" not in model:
        parser.error("Formal results must be collected on the Raspberry Pi. Use --smoke for development elsewhere.")
    root = Path(__file__).resolve().parent
    executable = root / "sobel_final"
    if not executable.is_file() or not Path(args.video).is_file():
        parser.error("Run make first and check the supplied video path.")
    folder = Path(args.output).resolve()
    folder.mkdir(parents=True, exist_ok=False)
    (folder / "status.txt").write_text("IN PROGRESS\n" + ("SMOKE TEST ONLY\n" if args.smoke else ""))
    save_setup(root, folder, args)
    tests, _ = invoke([str(executable), "--self-test"], folder / "self_test.txt")
    if not tests.get("pass"):
        raise RuntimeError("Synthetic correctness failed.")
    print(f"Synthetic tests passed: {tests['comparisons']} comparisons; hashes saved in self_test.txt.", flush=True)
    image = folder / "input.png"
    extracted, _ = invoke([str(executable), "--mode", "extract", "--input", str(Path(args.video).resolve()),
                           "--frame", str(args.frame), "--output", str(image)], folder / "extraction.txt", live=True)
    if not args.smoke and (extracted["width"], extracted["height"]) != (3840, 2160):
        raise RuntimeError("Formal input must be the provided 3840 x 2160 video.")
    (folder / "input_sha256.txt").write_text(hashlib.sha256(image.read_bytes()).hexdigest() + "  input.png\n")
    configs = [("reference", 1), ("buffered", 1)]
    configs += [(version, count) for version in ["bands", "persistent"] for count in counts]
    checks = []
    expected = None
    for version, count in configs:
        result, _ = invoke([str(executable), "--mode", "check", "--input", str(image), "--version", version,
                             "--threads", str(count), "--output", str(folder / f"check_{version}_{count}t.png")],
                            folder / f"check_{version}_{count}t.txt")
        if not result["pass"]:
            raise RuntimeError("Correctness gate failed.")
        if expected is None:
            expected = result["reference_checksum"]
        if result["checksum"] != expected:
            raise RuntimeError("Checksums differ between configurations.")
        checks.append(result)
    write_csv(folder / "correctness.csv", ["version", "threads", "reference_checksum", "checksum",
               "max_pixel_difference", "differing_pixels", "boundary_differing_pixels", "pass"], checks)
    print("All synthetic and representative-image comparisons passed.", flush=True)
    minimum = 0 if args.smoke else 2000
    iterations = args.iterations
    runs = 1 if args.smoke else args.runs
    baseline = before_run(folder, "initial", None, args.smoke)["temperature_c"]
    if not args.smoke:
        for attempt in range(8):
            durations = []
            for version, count in configs:
                label = f"pilot_{attempt}_{version}_{count}t"
                before = before_run(folder, label, baseline, False)
                invoke(benchmark_command(executable, image, version, count, iterations), folder / (label + "_warmup.txt"))
                result, _ = invoke(benchmark_command(executable, image, version, count, iterations), folder / (label + ".txt"))
                check_measurement(result, expected, iterations, 0)
                durations.append(result["elapsed_ms"])
                after_run(folder, label, before, False)
            fastest = min(durations)
            if fastest >= 3000:
                break
            iterations = max(iterations + 1, math.ceil(iterations * 3500 / max(fastest, 0.001)))
        else:
            raise RuntimeError("Could not choose a sufficiently long common iteration count.")
    (folder / "iterations.txt").write_text(str(iterations) + "\n")
    timing_dir = folder / "timings"
    timing_dir.mkdir()
    samples = []
    for run in range(1, runs + 1):
        order = configs[run - 1:] + configs[:run - 1]
        for version, count in order:
            label = f"timing_{version}_{count}t_run{run}"
            before = before_run(folder, label, baseline, args.smoke)
            warm, _ = invoke(benchmark_command(executable, image, version, count, iterations), timing_dir / (label + "_warmup.txt"))
            check_measurement(warm, expected, iterations, 0)
            result, _ = invoke(benchmark_command(executable, image, version, count, iterations), timing_dir / (label + ".txt"))
            check_measurement(result, expected, iterations, minimum)
            after = after_run(folder, label, before, args.smoke)
            result.update(run=run, before_temperature_c=before["temperature_c"], after_temperature_c=after["temperature_c"])
            samples.append(result)
            write_csv(folder / "timing_samples.csv", list(samples[0]), samples)
            print(f"Measured {version} {count}T run {run}/{runs}: {result['ms_per_frame']:.3f} ms/frame", flush=True)
    selection = summarize(folder, samples, configs, iterations, args.smoke)
    if not args.skip_perf:
        fixed = 4 if 4 in counts else counts[-1]
        counter_configs = [("reference", 1), ("buffered", 1), ("bands", fixed), ("persistent", fixed)]
        selected = (selection["version"], selection["threads"])
        if selected not in counter_configs:
            counter_configs.append(selected)
        collect_counters(folder, executable, image, counter_configs, iterations, expected, runs, baseline, args.smoke)
    if not args.skip_video:
        before = before_run(folder, "video", baseline, args.smoke)
        result, _ = invoke([str(executable), "--mode", "video", "--input", str(Path(args.video).resolve()),
                             "--version", selection["version"], "--threads", str(selection["threads"]),
                             "--seconds", str(2 if args.smoke else args.video_seconds),
                             "--output", str(folder / "final_video_edge.png")], folder / "video.txt", live=True)
        after_run(folder, "video", before, args.smoke)
        if not result["complete"] or not result["last_frame_pass"]:
            raise RuntimeError("Video measurement was incomplete or incorrect.")
        if not args.smoke and not (result["video_ended"] or result["wall_ms"] >= 300000):
            raise RuntimeError("Video run did not reach five minutes or the end of the video.")
        (folder / "video_result.json").write_text(json.dumps(result, indent=2) + "\n")
        print(f"Video processing FPS: {result['processing_fps']:.3f}; end-to-end FPS: {result['end_to_end_fps']:.3f}", flush=True)
    status = "SMOKE TEST COMPLETE - NOT FINAL PERFORMANCE EVIDENCE\n" if args.smoke else "MEASUREMENTS COMPLETE\n"
    if args.skip_perf:
        status += "COUNTERS SKIPPED - collect them before submission.\n"
    if args.skip_video:
        status += "VIDEO FPS RUN SKIPPED - collect it before submission.\n"
    if (folder / "counter_availability.csv").exists() or (folder / "perf/unavailable.txt").exists():
        status += "Some counter attempts were unavailable; report the saved errors and N/A values.\n"
    (folder / "status.txt").write_text(status)
    print(status + "Results: " + str(folder), flush=True)


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError, KeyError, KeyboardInterrupt) as error:
        print("Error: " + str(error), file=sys.stderr)
        sys.exit(1)
