"""The worker protocol: JSONL schema, exit-code mapping, cancel, and timeout.

The parent is exercised against a real subprocess running
``tests/fixtures/stub_worker.py``, so the parser, reader threads, process tree
termination, and error mapping all cross a process boundary. No torch or Demucs
is involved and no external binary is needed, so this is a unit-layer test.
"""

from __future__ import annotations

import logging
import struct
import sys
import threading
import time
from pathlib import Path

import pytest

from stemforge import errors
from stemforge.domain.cancellation import CancelToken
from stemforge.engines.separation import (
    SeparationOutputs,
    WeightFile,
    WorkerSeparationEngine,
)
from stemforge.errors import JobCancelled, StemForgeError
from stemforge.worker_protocol import (
    EVENT_DONE,
    EVENT_ERROR,
    EVENT_HELLO,
    EVENT_OUTPUT,
    EVENT_PROGRESS,
    EVENT_STAGE,
    EXIT_INVALID_INPUT,
    EXIT_OK,
    PROTOCOL_VERSION,
    ProtocolError,
    format_event,
    is_safe_relative_output,
    parse_event,
)

pytestmark = pytest.mark.unit

STUB_WORKER = Path(__file__).resolve().parents[1] / "fixtures" / "stub_worker.py"
LOG = logging.getLogger("test.worker-protocol")

HELLO = (
    '{"v":1,"event":"hello","engine":"demucs","engine_version":"4.1.0",'
    '"model":"htdemucs","model_revision":"cbc8a9b","device":"cpu",'
    '"sample_rate":44100,"threads":8,'
    '"stems":["vocals","drums","bass","other"]}'
)
HELLO_SIX = (
    '{"v":1,"event":"hello","engine":"demucs","engine_version":"4.1.0",'
    '"model":"htdemucs_6s","model_revision":"3c5ee475","device":"cpu",'
    '"sample_rate":44100,"threads":8,'
    '"stems":["vocals","drums","bass","other","guitar","piano"]}'
)


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


def test_format_event_adds_the_protocol_version_and_round_trips() -> None:
    line = format_event(
        {
            "event": EVENT_PROGRESS,
            "stage": "separate",
            "fraction": 0.25,
            "segment": 2,
            "segments": 4,
            "audio_seconds_done": 10.0,
            "audio_seconds_total": 40.0,
            "eta_seconds": 30.0,
        }
    )

    assert line.endswith("\n")
    assert '"v":1' in line
    event = parse_event(line)
    assert event is not None
    assert event.event == EVENT_PROGRESS
    assert event.fraction == 0.25
    assert event.stage == "separate"
    assert event.segment == 2
    assert event.segments == 4
    assert event.audio_seconds_done == 10.0
    assert event.audio_seconds_total == 40.0
    assert event.eta_seconds == 30.0


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (HELLO, EVENT_HELLO),
        (HELLO_SIX, EVENT_HELLO),
        ('{"v":1,"event":"stage","stage":"model_load","state":"start"}', EVENT_STAGE),
        (
            '{"v":1,"event":"stage","stage":"model_load","state":"end","seconds":1.98}',
            EVENT_STAGE,
        ),
        (
            '{"v":1,"event":"progress","stage":"separate","fraction":0.5,'
            '"segment":1,"segments":2,"audio_seconds_done":1.0,'
            '"audio_seconds_total":2.0,"eta_seconds":1.0}',
            EVENT_PROGRESS,
        ),
        (
            '{"v":1,"event":"output","stem":"vocals","path":"vocals.wav",'
            '"format":"wav","sample_rate":44100,"channels":2}',
            EVENT_OUTPUT,
        ),
        (
            '{"v":1,"event":"done","elapsed_seconds":1.5,"outputs":'
            '["vocals","drums","bass","other","instrumental"]}',
            EVENT_DONE,
        ),
        ('{"v":1,"event":"error","code":"separation.engine_error"}', EVENT_ERROR),
    ],
)
def test_known_events_parse(line: str, expected: str) -> None:
    event = parse_event(line)
    assert event is not None
    assert event.event == expected


def test_unknown_events_are_ignored_for_forward_compatibility() -> None:
    assert parse_event('{"v":1,"event":"future","payload":{}}') is None


@pytest.mark.parametrize(
    ("line", "match"),
    [
        ("", "empty"),
        ("not json", "non-JSON"),
        ("[]", "not a JSON object"),
        ('{"event":"hello"}', "integer v"),
        ('{"v":2,"event":"hello"}', "unsupported protocol version"),
        ('{"v":1}', "no event name"),
        ('{"v":1,"event":"hello","engine":"demucs"}', "hello"),
        ('{"v":1,"event":"stage","stage":"model_load","state":"middle"}', "state"),
        ('{"v":1,"event":"stage","state":"start"}', "stage"),
        ('{"v":1,"event":"progress","stage":"separate"}', "fraction"),
        ('{"v":1,"event":"progress","stage":"separate","fraction":1.5}', "0..1"),
        (
            '{"v":1,"event":"progress","stage":"separate","fraction":0.5,"segment":2,"segments":1}',
            "exceeds",
        ),
        (
            '{"v":1,"event":"output","stem":"vocals","path":"/tmp/vocals.wav",'
            '"format":"wav","sample_rate":44100,"channels":2}',
            "unsafe",
        ),
        (
            '{"v":1,"event":"output","stem":"vocals","path":"../vocals.wav",'
            '"format":"wav","sample_rate":44100,"channels":2}',
            "unsafe",
        ),
        (
            '{"v":1,"event":"output","stem":"kazoo","path":"kazoo.wav",'
            '"format":"wav","sample_rate":44100,"channels":2}',
            "unknown output",
        ),
        (
            '{"v":1,"event":"hello","engine":"demucs","engine_version":"4.1.0",'
            '"model":"htdemucs","model_revision":"x","device":"cpu",'
            '"sample_rate":44100,"threads":8,"stems":["kazoo"]}',
            "unknown names",
        ),
        (
            '{"v":1,"event":"output","stem":"vocals","path":"vocals.wav",'
            '"format":"mp3","sample_rate":44100,"channels":2}',
            "format",
        ),
        ('{"v":1,"event":"done","elapsed_seconds":1.0}', "outputs"),
        ('{"v":1,"event":"done","outputs":["vocals"]}', "elapsed"),
        (
            '{"v":1,"event":"done","elapsed_seconds":1.0,"outputs":'
            '["vocals","drums","bass","other"]}',
            "instrumental",
        ),
        (
            '{"v":1,"event":"done","elapsed_seconds":1.0,"outputs":'
            '["vocals","drums","bass","other","instrumental","instrumental"]}',
            "repeat",
        ),
        ('{"v":1,"event":"error"}', "no code"),
        ('{"v":1,"event":"error","code":"x","retryable":"yes"}', "boolean"),
    ],
)
def test_malformed_events_raise_protocol_error(line: str, match: str) -> None:
    with pytest.raises(ProtocolError, match=match):
        parse_event(line)


def test_protocol_version_is_one() -> None:
    assert PROTOCOL_VERSION == 1


def test_block_count_is_the_one_plan_shared_by_parent_and_worker() -> None:
    from stemforge.worker_protocol import block_count

    sample_rate = 44_100
    assert block_count(total_frames=0, block_frames=480 * sample_rate, fade_frames=sample_rate) == 0
    assert (
        block_count(
            total_frames=sample_rate, block_frames=480 * sample_rate, fade_frames=sample_rate
        )
        == 1
    )
    assert (
        block_count(
            total_frames=1800 * sample_rate,
            block_frames=480 * sample_rate,
            fade_frames=sample_rate,
        )
        == 4
    )


@pytest.mark.parametrize(
    ("path", "safe"),
    [
        ("vocals.wav", True),
        ("instrumental.wav", True),
        ("sub/vocals.wav", False),
        ("../vocals.wav", False),
        ("/vocals.wav", False),
        ("C:/vocals.wav", False),
        ("vocals.mp3", False),
        ("", False),
    ],
)
def test_only_bare_wav_names_are_safe_outputs(path: str, safe: bool) -> None:
    assert is_safe_relative_output(path) is safe


# ---------------------------------------------------------------------------
# Parent against the stub worker
# ---------------------------------------------------------------------------


def write_input(path: Path, *, frames: int = 4410, sample_rate: int = 44_100) -> Path:
    data = struct.pack(f"<{frames * 2}f", *([0.1] * (frames * 2)))
    header = bytearray(56)
    header[0:4] = b"RIFF"
    struct.pack_into("<I", header, 4, 48 + len(data))
    header[8:12] = b"WAVE"
    header[12:16] = b"fmt "
    struct.pack_into("<I", header, 16, 16)
    struct.pack_into("<HHIIHH", header, 20, 3, 2, sample_rate, sample_rate * 8, 8, 32)
    header[36:40] = b"fact"
    struct.pack_into("<I", header, 40, 4)
    struct.pack_into("<I", header, 44, frames)
    header[48:52] = b"data"
    struct.pack_into("<I", header, 52, len(data))
    path.write_bytes(header + data)
    return path


@pytest.fixture
def harness(tmp_path: Path) -> tuple[WorkerSeparationEngine, Path, Path, Path]:
    weights = tmp_path / "weights.safetensors"
    weights.write_bytes(b"not really weights")
    canonical = write_input(tmp_path / "canonical.wav")
    out = tmp_path / "out"
    engine = WorkerSeparationEngine(
        argv=[sys.executable, str(STUB_WORKER), "--mode", "ok"],
        poll_interval_s=0.01,
        cancel_grace_s=1.0,
    )
    return engine, canonical, out, weights


def run_engine(
    engine: WorkerSeparationEngine,
    canonical: Path,
    out: Path,
    weights: Path,
    *,
    expected_stems: tuple[str, ...] | None = None,
    cancel: CancelToken | None = None,
    timeout_s: float | None = None,
    progress: list[tuple[float, str, str]] | None = None,
    model_name: str = "htdemucs",
    model_revision: str = "",
) -> SeparationOutputs:
    sink = progress if progress is not None else []
    return engine.separate(
        canonical,
        out,
        model_files=(WeightFile(path=weights),),
        expected_stems=expected_stems,
        expected_duration_s=0.1,
        progress=lambda fraction, stage, detail: sink.append((fraction, stage, detail)),
        cancel=cancel if cancel is not None else CancelToken(),
        log=LOG,
        timeout_s=timeout_s,
        model_name=model_name,
        model_revision=model_revision,
    )


def test_ok_returns_all_five_outputs_and_monotonic_progress(
    harness: tuple[WorkerSeparationEngine, Path, Path, Path],
) -> None:
    engine, canonical, out, weights = harness
    events: list[tuple[float, str, str]] = []

    outputs = run_engine(engine, canonical, out, weights, progress=events)

    assert sorted(outputs.outputs) == ["bass", "drums", "instrumental", "other", "vocals"]
    assert all(path.is_file() for path in outputs.outputs.values())
    fractions = [fraction for fraction, _stage, _detail in events]
    assert fractions == sorted(fractions)
    assert fractions[-1] == 1.0
    assert all(0.0 <= fraction <= 1.0 for fraction in fractions)
    assert "Separate" in {stage for _fraction, stage, _detail in events}


def test_unknown_events_are_skipped_without_failing(
    harness: tuple[WorkerSeparationEngine, Path, Path, Path],
) -> None:
    engine, canonical, out, weights = harness
    engine = WorkerSeparationEngine(
        argv=[sys.executable, str(STUB_WORKER), "--mode", "unknown-event"],
        poll_interval_s=0.01,
    )

    outputs = run_engine(engine, canonical, out, weights)

    assert len(outputs.outputs) == 5


def test_six_stem_hello_and_done_are_accepted(
    harness: tuple[WorkerSeparationEngine, Path, Path, Path],
) -> None:
    engine, canonical, out, weights = harness
    engine = WorkerSeparationEngine(
        argv=[sys.executable, str(STUB_WORKER), "--mode", "six"],
        poll_interval_s=0.01,
    )
    roles = ("vocals", "drums", "bass", "other", "guitar", "piano")

    outputs = run_engine(engine, canonical, out, weights, expected_stems=roles)

    assert sorted(outputs.outputs) == sorted((*roles, "instrumental"))


def test_a_hello_model_and_revision_matching_the_pin_are_accepted(
    harness: tuple[WorkerSeparationEngine, Path, Path, Path],
) -> None:
    engine, canonical, out, weights = harness

    outputs = run_engine(
        engine,
        canonical,
        out,
        weights,
        model_name="htdemucs",
        model_revision="test-revision",
    )

    assert len(outputs.outputs) == 5


def test_a_hello_model_that_differs_from_the_pin_is_an_engine_error(
    harness: tuple[WorkerSeparationEngine, Path, Path, Path],
) -> None:
    engine, canonical, out, weights = harness

    with pytest.raises(StemForgeError) as raised:
        run_engine(engine, canonical, out, weights, model_name="htdemucs_ft")

    assert raised.value.code == errors.SEPARATION_ENGINE_ERROR
    assert "reason=hello_model" in (raised.value.detail or "")


def test_a_hello_revision_that_differs_from_the_pin_is_an_engine_error(
    harness: tuple[WorkerSeparationEngine, Path, Path, Path],
) -> None:
    engine, canonical, out, weights = harness

    with pytest.raises(StemForgeError) as raised:
        run_engine(engine, canonical, out, weights, model_revision="other-revision")

    assert raised.value.code == errors.SEPARATION_ENGINE_ERROR
    assert "reason=hello_model_revision" in (raised.value.detail or "")


def test_a_hello_role_set_that_differs_from_the_pin_is_an_engine_error(
    harness: tuple[WorkerSeparationEngine, Path, Path, Path],
) -> None:
    engine, canonical, out, weights = harness
    engine = WorkerSeparationEngine(
        argv=[sys.executable, str(STUB_WORKER), "--mode", "hello-six"],
        poll_interval_s=0.01,
    )

    with pytest.raises(StemForgeError) as raised:
        run_engine(
            engine,
            canonical,
            out,
            weights,
            expected_stems=("vocals", "drums", "bass", "other"),
        )

    assert raised.value.code == errors.SEPARATION_ENGINE_ERROR
    assert "reason=hello_stems" in (raised.value.detail or "")


def test_a_different_reporting_order_is_the_same_role_set(
    harness: tuple[WorkerSeparationEngine, Path, Path, Path],
) -> None:
    engine, canonical, out, weights = harness
    engine = WorkerSeparationEngine(
        argv=[sys.executable, str(STUB_WORKER), "--mode", "hello-reordered"],
        poll_interval_s=0.01,
    )

    outputs = run_engine(
        engine,
        canonical,
        out,
        weights,
        expected_stems=("vocals", "drums", "bass", "other"),
    )

    assert list(outputs.outputs) == [
        "vocals",
        "drums",
        "bass",
        "other",
        "instrumental",
    ]


def test_a_six_stem_model_missing_a_role_is_output_invalid(
    harness: tuple[WorkerSeparationEngine, Path, Path, Path],
) -> None:
    engine, canonical, out, weights = harness
    engine = WorkerSeparationEngine(
        argv=[sys.executable, str(STUB_WORKER), "--mode", "six-missing-role"],
        poll_interval_s=0.01,
    )
    roles = ("vocals", "drums", "bass", "other", "guitar", "piano")

    with pytest.raises(StemForgeError) as raised:
        run_engine(engine, canonical, out, weights, expected_stems=roles)

    assert raised.value.code == errors.SEPARATION_OUTPUT_INVALID
    assert "piano" in (raised.value.detail or "")


def test_a_role_the_model_does_not_produce_is_output_invalid(
    harness: tuple[WorkerSeparationEngine, Path, Path, Path],
) -> None:
    engine, canonical, out, weights = harness
    engine = WorkerSeparationEngine(
        argv=[sys.executable, str(STUB_WORKER), "--mode", "six-extra-role"],
        poll_interval_s=0.01,
    )
    declared = ("vocals", "drums", "bass", "other", "guitar")

    with pytest.raises(StemForgeError) as raised:
        run_engine(engine, canonical, out, weights, expected_stems=declared)

    assert raised.value.code == errors.SEPARATION_OUTPUT_INVALID
    assert "piano" in (raised.value.detail or "")


def test_a_missing_role_is_output_invalid(
    harness: tuple[WorkerSeparationEngine, Path, Path, Path],
) -> None:
    engine, canonical, out, weights = harness
    engine = WorkerSeparationEngine(
        argv=[sys.executable, str(STUB_WORKER), "--mode", "missing-role"],
        poll_interval_s=0.01,
    )

    with pytest.raises(StemForgeError) as raised:
        run_engine(
            engine,
            canonical,
            out,
            weights,
            expected_stems=("vocals", "drums", "bass", "other"),
        )

    assert raised.value.code == errors.SEPARATION_OUTPUT_INVALID
    assert "other" in (raised.value.detail or "")


def test_an_extra_role_is_output_invalid(
    harness: tuple[WorkerSeparationEngine, Path, Path, Path],
) -> None:
    engine, canonical, out, weights = harness
    engine = WorkerSeparationEngine(
        argv=[sys.executable, str(STUB_WORKER), "--mode", "extra-role"],
        poll_interval_s=0.01,
    )

    with pytest.raises(StemForgeError) as raised:
        run_engine(
            engine,
            canonical,
            out,
            weights,
            expected_stems=("vocals", "drums", "bass", "other"),
        )

    assert raised.value.code == errors.SEPARATION_OUTPUT_INVALID
    assert "guitar" in (raised.value.detail or "")


def test_a_done_set_that_differs_from_the_pin_is_an_engine_error(
    harness: tuple[WorkerSeparationEngine, Path, Path, Path],
) -> None:
    engine, canonical, out, weights = harness
    engine = WorkerSeparationEngine(
        argv=[sys.executable, str(STUB_WORKER), "--mode", "done-missing-role"],
        poll_interval_s=0.01,
    )

    with pytest.raises(StemForgeError) as raised:
        run_engine(
            engine,
            canonical,
            out,
            weights,
            expected_stems=("vocals", "drums", "bass", "other"),
        )

    assert raised.value.code == errors.SEPARATION_ENGINE_ERROR
    assert "reason=done_outputs" in (raised.value.detail or "")


def test_a_non_json_line_is_a_protocol_mismatch(
    harness: tuple[WorkerSeparationEngine, Path, Path, Path],
) -> None:
    engine, canonical, out, weights = harness
    engine = WorkerSeparationEngine(
        argv=[sys.executable, str(STUB_WORKER), "--mode", "malformed"],
    )

    with pytest.raises(StemForgeError) as raised:
        run_engine(engine, canonical, out, weights)

    assert raised.value.code == errors.SEPARATION_PROTOCOL_MISMATCH
    assert "non-JSON" in (raised.value.detail or "")


def test_a_different_protocol_version_is_a_protocol_mismatch(
    harness: tuple[WorkerSeparationEngine, Path, Path, Path],
) -> None:
    engine, canonical, out, weights = harness
    engine = WorkerSeparationEngine(
        argv=[sys.executable, str(STUB_WORKER), "--mode", "version"],
    )

    with pytest.raises(StemForgeError) as raised:
        run_engine(engine, canonical, out, weights)

    assert raised.value.code == errors.SEPARATION_PROTOCOL_MISMATCH
    assert "version" in (raised.value.detail or "")


def test_a_crash_maps_to_worker_crashed_with_the_stderr_tail(
    harness: tuple[WorkerSeparationEngine, Path, Path, Path],
) -> None:
    engine, canonical, out, weights = harness
    engine = WorkerSeparationEngine(
        argv=[sys.executable, str(STUB_WORKER), "--mode", "crash"],
    )

    with pytest.raises(StemForgeError) as raised:
        run_engine(engine, canonical, out, weights)

    assert raised.value.code == errors.SEPARATION_WORKER_CRASHED
    assert "synthetic crash" in (raised.value.detail or "")
    assert raised.value.context["returncode"] == 7


def test_a_handled_error_keeps_its_code(
    harness: tuple[WorkerSeparationEngine, Path, Path, Path],
) -> None:
    engine, canonical, out, weights = harness
    engine = WorkerSeparationEngine(
        argv=[sys.executable, str(STUB_WORKER), "--mode", "error"],
    )

    with pytest.raises(StemForgeError) as raised:
        run_engine(engine, canonical, out, weights)

    assert raised.value.code == errors.SEPARATION_ENGINE_ERROR
    assert raised.value.detail == "reason=stub"


def test_an_unknown_worker_code_falls_back_to_engine_error(
    harness: tuple[WorkerSeparationEngine, Path, Path, Path],
) -> None:
    engine, canonical, out, weights = harness
    engine = WorkerSeparationEngine(
        argv=[sys.executable, str(STUB_WORKER), "--mode", "error-unknown"],
    )

    with pytest.raises(StemForgeError) as raised:
        run_engine(engine, canonical, out, weights)

    assert raised.value.code == errors.SEPARATION_ENGINE_ERROR
    assert raised.value.context["worker_code"] == "separation.mystery"


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("exit2-no-error", errors.SEPARATION_PROTOCOL_MISMATCH),
        ("exit3", errors.SEPARATION_MODEL_MISSING),
        ("exit4", errors.SEPARATION_ENGINE_ERROR),
        ("silent", errors.SEPARATION_PROTOCOL_MISMATCH),
        ("missing-output", errors.SEPARATION_OUTPUT_INVALID),
        ("bad-path", errors.SEPARATION_PROTOCOL_MISMATCH),
    ],
)
def test_exit_and_output_failures_map_to_coded_errors(
    harness: tuple[WorkerSeparationEngine, Path, Path, Path],
    mode: str,
    expected: str,
) -> None:
    engine, canonical, out, weights = harness
    engine = WorkerSeparationEngine(argv=[sys.executable, str(STUB_WORKER), "--mode", mode])

    with pytest.raises(StemForgeError) as raised:
        run_engine(engine, canonical, out, weights)

    assert raised.value.code == expected


def test_a_missing_weights_file_is_refused_before_spawn(
    harness: tuple[WorkerSeparationEngine, Path, Path, Path],
) -> None:
    engine, canonical, out, _weights = harness
    missing = out.parent / "absent.safetensors"

    with pytest.raises(StemForgeError) as raised:
        run_engine(engine, canonical, out, missing)

    assert raised.value.code == errors.SEPARATION_MODEL_MISSING
    assert not out.exists()


def test_cancel_closes_stdin_and_raises_job_cancelled(
    harness: tuple[WorkerSeparationEngine, Path, Path, Path],
) -> None:
    engine, canonical, out, weights = harness
    engine = WorkerSeparationEngine(
        argv=[sys.executable, str(STUB_WORKER), "--mode", "hang"],
        poll_interval_s=0.01,
        cancel_grace_s=2.0,
    )
    cancel = CancelToken()
    timer = threading.Timer(0.2, cancel.cancel)
    timer.start()
    started = time.monotonic()
    try:
        with pytest.raises(JobCancelled):
            run_engine(engine, canonical, out, weights, cancel=cancel)
    finally:
        timer.cancel()

    assert time.monotonic() - started < 10.0
    assert not (out / "vocals.wav").exists()


def test_a_timeout_terminates_the_worker(
    harness: tuple[WorkerSeparationEngine, Path, Path, Path],
) -> None:
    engine, canonical, out, weights = harness
    engine = WorkerSeparationEngine(
        argv=[sys.executable, str(STUB_WORKER), "--mode", "slow"],
        poll_interval_s=0.01,
    )
    started = time.monotonic()

    with pytest.raises(StemForgeError) as raised:
        run_engine(engine, canonical, out, weights, timeout_s=0.4)

    assert raised.value.code == errors.SEPARATION_ENGINE_ERROR
    assert "timeout" in (raised.value.detail or "")
    assert time.monotonic() - started < 10.0


def test_the_default_development_command_is_the_worker_module() -> None:
    engine = WorkerSeparationEngine()
    argv = engine.command(
        Path("in.wav"),
        Path("out"),
        model_files=(WeightFile(path=Path("weights.safetensors")),),
        expected_duration_s=1.0,
        threads=2,
    )

    assert "stemforge.workers.separation" in argv
    assert "--input" in argv
    assert "--model-path" in argv
    assert argv[argv.index("--threads") + 1] == "2"
    assert EXIT_OK == 0


def test_a_bag_passes_every_file_with_its_designated_stem() -> None:
    engine = WorkerSeparationEngine()

    argv = engine.command(
        Path("in.wav"),
        Path("out"),
        model_files=(
            WeightFile(path=Path("drums.safetensors"), stem="drums"),
            WeightFile(path=Path("bass.safetensors"), stem="bass"),
        ),
        expected_duration_s=1.0,
        model_name="htdemucs_ft",
        model_revision="rev",
    )

    paths = [argv[index + 1] for index, part in enumerate(argv) if part == "--model-path"]
    stems = [argv[index + 1] for index, part in enumerate(argv) if part == "--model-stem"]
    assert paths == ["drums.safetensors", "bass.safetensors"]
    assert stems == ["drums", "bass"]
    assert argv[argv.index("--model") + 1] == "htdemucs_ft"
    assert argv[argv.index("--model-revision") + 1] == "rev"


@pytest.mark.unit
def test_the_entry_point_dispatches_worker_flags_without_touching_the_app(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from stemforge.__main__ import main

    assert main(["--worker", "separation", "--input", "in.wav", "--out", "out"]) == (
        EXIT_INVALID_INPUT
    )
    output = capsys.readouterr().out.strip()
    event = parse_event(output.splitlines()[0])
    assert event is not None
    assert event.event == EVENT_ERROR
    assert "model-path" in (event.detail or "")


@pytest.mark.unit
def test_an_unknown_worker_is_rejected(capsys: pytest.CaptureFixture[str]) -> None:
    from stemforge.__main__ import main

    assert main(["--worker", "nope"]) == 4
    assert "unknown worker" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# Block math and the float WAV writer
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_the_block_plan_covers_every_frame_exactly_once_with_one_second_overlap() -> None:
    from stemforge.workers.separation import _plan_blocks

    sample_rate = 44_100
    block = 480 * sample_rate
    fade = 1 * sample_rate
    total = 1800 * sample_rate

    blocks = _plan_blocks(total, block, fade)

    assert len(blocks) == 4
    assert blocks[0].start == 0
    assert [item.start for item in blocks] == [index * (block - fade) for index in range(4)]
    assert all(item.length == block for item in blocks[:-1])
    written = sum(item.length for item in blocks) - fade * (len(blocks) - 1)
    assert written == total


@pytest.mark.unit
def test_a_short_track_is_a_single_block() -> None:
    from stemforge.workers.separation import _plan_blocks

    blocks = _plan_blocks(44_100, 480 * 44_100, 44_100)

    assert len(blocks) == 1
    assert blocks[0].length == 44_100


@pytest.mark.unit
def test_the_worker_sums_instrumental_in_memory_not_with_ffmpeg() -> None:
    import numpy

    from stemforge.workers.separation import _instrumental

    current = {
        "vocals": numpy.array([[1.0, 1.0]], dtype="float32"),
        "drums": numpy.array([[0.25, -0.5]], dtype="float32"),
        "bass": numpy.array([[0.5, 0.25]], dtype="float32"),
        "other": numpy.array([[-0.25, 0.25]], dtype="float32"),
    }

    instrumental = _instrumental(numpy, current, ("drums", "bass", "other"))

    assert instrumental.dtype == numpy.float32
    assert instrumental.tolist() == [[0.5, 0.0]]


@pytest.mark.unit
def test_the_float_wav_writer_round_trips_without_clamping(tmp_path: Path) -> None:
    from stemforge.workers.separation import _FloatWavWriter, _read_wav_info

    path = tmp_path / "out.wav"
    writer = _FloatWavWriter(path, sample_rate=44_100)
    samples = [[1.5, -1.5], [0.25, -0.25], [0.0, 0.0]]
    import numpy

    writer.write(numpy.array(samples, dtype="float32"))
    writer.close()

    info = _read_wav_info(path)
    assert info.sample_rate == 44_100
    assert info.channels == 2
    assert info.frames == 3
    values = numpy.frombuffer(path.read_bytes()[info.data_offset :], dtype="<f4")
    assert values.tolist() == [1.5, -1.5, 0.25, -0.25, 0.0, 0.0]
