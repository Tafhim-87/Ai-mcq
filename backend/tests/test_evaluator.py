from app.omr.evaluator import ExamEvaluator


def test_evaluation_scoring():
    mock_recognized = {
        "1": {"question_status": "single_marked", "detected_answer": "A", "requires_manual_review": False},
        "2": {"question_status": "single_marked", "detected_answer": "C", "requires_manual_review": False},
        "3": {"question_status": "blank", "detected_answer": None, "requires_manual_review": False},
        "4": {"question_status": "multiple_marked", "detected_answer": None, "requires_manual_review": True},
    }

    exam_config = {
        "marks_per_question": 1.0,
        "negative_marks": 0.25,
        "penalize_multiple": True,
        "answer_key": {"1": "A", "2": "B", "3": "C", "4": "D"},
    }

    res = ExamEvaluator.evaluate(mock_recognized, exam_config)
    assert res["correct_count"] == 1
    assert res["wrong_count"] == 1
    assert res["unanswered_count"] == 1
    assert res["multiple_marked_count"] == 1
    assert res["total_score"] == 0.5
    assert res["needs_manual_audit"] is True


def test_negative_score_is_floored_and_multiple_penalty_can_be_disabled():
    recognized = {
        "1": {"question_status": "multiple_marked", "detected_answer": None},
        "2": {"question_status": "single_marked", "detected_answer": "B"},
    }
    config = {
        "answer_key": {"1": "A", "2": "A"},
        "marks_per_question": 1.0,
        "negative_marks": 0.25,
        "penalize_multiple": False,
    }

    result = ExamEvaluator.evaluate(recognized, config)

    assert result["total_score"] == 0.0
    assert result["percentage"] == 0.0
    assert result["details"]["1"]["score_delta"] == 0.0
    assert result["details"]["2"]["score_delta"] == -0.25
