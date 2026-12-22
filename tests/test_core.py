"""Minimal tests for the pure-Python core (prediction, job tracking, map)."""

from custom_components.vacuum_assistant.job import EVENT_STUCK, RESULT_COMPLETED, Job
from custom_components.vacuum_assistant.map_utils import normalize_map, pixels_to_runs
from custom_components.vacuum_assistant.predictor import RunRecord, estimate, fit_robot


def test_predictor_separates_rooms_from_combined_runs():
    # true times: overhead 100, A=300, B=600, C=900 (single pass, vacuum)
    truth = {"A": 300, "B": 600, "C": 900}
    combos = [["A", "B"], ["B", "C"], ["A", "C"], ["A", "B", "C"]] * 3
    records = [
        RunRecord(rooms=c, mode="vacuum", passes=1, duration=100 + sum(truth[r] for r in c), ts=i)
        for i, c in enumerate(combos)
    ]
    priors = {"A": 500, "B": 500, "C": 500}
    model = fit_robot(records, {"vacuum": priors}, 120, 0.95)
    secs, samples = estimate(model, ["C"], "vacuum", 1, priors, 120, 0.95)
    assert samples == len(records)
    assert abs(secs - 1000) < 120  # ~overhead + C, never cleaned alone


def test_job_excludes_stuck_time_and_completes_after_grace():
    job = Job("r", ["A"], ["1"], "vacuum", "vacuum", 1, predicted=600,
              expected_area_m2=None, created_at=0)
    job.on_state("docked", 1)          # still starting, ignored
    job.on_state("cleaning", 10)
    assert job.on_state("error", 100) is None          # notify only if it lasts
    assert job.on_state("error", 130) == EVENT_STUCK
    job.on_state("idle", 300)          # freed by hand: waits, timer paused
    assert job.tick(1000, grace=120, start_timeout=180) is None
    job.on_state("cleaning", 1000)     # resumed: same run
    job.on_state("returning", 1100)
    job.on_state("docked", 1150)
    assert job.tick(1300, grace=120, start_timeout=180) == RESULT_COMPLETED
    assert job.is_valid()
    assert job.duration == 100 + 150  # "starting" (0-10 s) counts too
    assert job.stuck_seconds == 200


def test_low_battery_error_is_not_stuck():
    job = Job("r", ["A"], ["1"], "vacuum", "vacuum", 1, predicted=600,
              expected_area_m2=None, created_at=0)
    job.on_state("cleaning", 10)
    low = {"level": "info", "subsystem": "power", "message": "Low battery"}
    assert job.on_state("error", 100, error=low) is None
    assert job.on_state("error", 200, error=low) is None
    assert job.phase == "charging"
    job.on_state("cleaning", 300)
    assert job.active_seconds == 100 and job.charging_seconds == 200


def test_dock_trip_mid_job_does_not_finish():
    job = Job("r", ["A"], ["1"], "mop", "mop", 1, 600, None, created_at=0)
    job.on_state("cleaning", 5)
    job.on_state("docked", 100)        # mop wash
    job.on_state("cleaning", 160)
    assert job.phase == "active" and job.end_candidate_at is None


def test_map_normalize_legacy_pixels():
    assert pixels_to_runs([0, 0, 1, 0, 2, 0, 5, 1]) == [0, 0, 3, 5, 1, 1]
    raw = {
        "pixelSize": 5,
        "layers": [{"type": "segment", "pixels": [0, 0, 1, 0],
                    "metaData": {"segmentId": "16", "name": "Kitchen", "area": 50000}}],
        "entities": [{"type": "robot_position", "points": [10, 5], "metaData": {"angle": 90}},
                     {"type": "path", "points": [0, 0, 1, 1, 50, 0]}],
    }
    m = normalize_map(raw)
    assert m["segments"][0]["id"] == "16" and m["segments"][0]["area_m2"] == 5.0
    assert m["robot"] == {"x": 2.0, "y": 1.0, "angle": 90}
    assert m["paths"] == [[0.0, 0.0, 10.0, 0.0]]  # sub-pixel step dropped, pixels / pixelSize


def test_recharge_with_resumable_flag_is_not_counted():
    job = Job("r", ["A"], ["1"], "vacuum", "vacuum", 1, 3600, None, created_at=0)
    job.on_state("cleaning", 0, resumable=True)
    job.on_state("docked", 1000, resumable=True)          # recharging mid-task
    assert job.phase == "charging"
    assert job.tick(5000, grace=120, start_timeout=180) is None
    job.on_state("cleaning", 8200, resumable=True)        # resumes after 2 h
    job.on_state("docked", 9000, resumable=False)         # done
    assert job.tick(9010, grace=120, start_timeout=180) is None
    assert job.tick(9030, grace=120, start_timeout=180) == RESULT_COMPLETED
    assert job.duration == 1000 + 800
    assert job.charging_seconds == 7200


def test_recharge_heuristic_without_flag():
    job = Job("r", ["A"], ["1"], "vacuum", "vacuum", 1, 3600, expected_area_m2=100, created_at=0)
    job.on_state("cleaning", 0)
    job.update_area(40)                                   # 40% done
    job.on_state("docked", 1000, battery=80)
    assert job.phase == "charging"                        # area says unfinished
    job.on_state("docked", 1100, battery=100)
    assert job.tick(1100 + 599, grace=120, start_timeout=180) is None
    assert job.tick(1100 + 600, grace=120, start_timeout=180) == RESULT_COMPLETED
    assert job.duration == 1000                           # charging excluded


def test_sanitize_drops_broken_entries_instead_of_failing():
    from custom_components.vacuum_assistant.sanitize import sanitize_data, sanitize_history

    data, problems = sanitize_data(
        {
            "rooms": [{"id": "k", "name": "Kitchen"}, "garbage", {"name": "no id"}],
            "robots": [{"id": "r", "entity_id": "vacuum.x", "url": "http://x",
                        "segment_map": {"1": "k", "2": "missing-room"}}],
            "selection": {"rooms": ["k", "zzz"], "mode": "bogus", "passes": 9},
            "jobs": {"r": {}, "unknown-robot": {}},
        }
    )
    assert [r["id"] for r in data["rooms"]] == ["k"]
    assert data["robots"][0]["segment_map"] == {"1": "k"}
    assert data["selection"] == {"rooms": ["k"], "mode": "vacuum", "passes": 1}
    assert list(data["jobs"]) == ["r"]
    assert problems
    assert sanitize_data("not a dict")[0]["rooms"] == []
    history, dropped = sanitize_history({"r": [{"rooms": ["k"], "mode": "vacuum", "passes": 1,
                                                "duration": 600}, {"duration": "x"}]})
    assert len(history["r"]) == 1 and dropped == 1


def test_infer_passes_for_runs_started_in_valetudo():
    from custom_components.vacuum_assistant.predictor import infer_passes

    # priors only: 1 pass = 100 + 600 s, 2 passes = 100 + 1.95 * 600 s
    assert infer_passes(None, ["A"], "vacuum", 1250, {"A": 600}, 100, 0.95) == 2
    assert infer_passes(None, ["A"], "vacuum", 720, {"A": 600}, 100, 0.95) == 1
    assert infer_passes(None, ["A"], "vacuum", 5000, {"A": 600}, 100, 0.95) is None  # fits nothing
