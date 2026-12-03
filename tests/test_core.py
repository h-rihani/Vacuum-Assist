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
    assert job.on_state("error", 100) == EVENT_STUCK
    job.on_state("cleaning", 400)      # 300 s stuck
    job.on_state("returning", 500)
    job.on_state("docked", 550)
    assert job.tick(600, grace=120, start_timeout=180) is None
    assert job.tick(700, grace=120, start_timeout=180) == RESULT_COMPLETED
    assert job.is_valid()
    assert job.duration == 550 - 300
    assert job.stuck_seconds == 300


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
        "entities": [{"type": "robot_position", "points": [10, 5], "metaData": {"angle": 90}}],
    }
    m = normalize_map(raw)
    assert m["segments"][0]["id"] == "16" and m["segments"][0]["area_m2"] == 5.0
    assert m["robot"] == {"x": 2.0, "y": 1.0, "angle": 90}
