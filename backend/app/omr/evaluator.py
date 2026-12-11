from typing import Any, Dict


class ExamEvaluator:
    @staticmethod
    def evaluate(recognized_questions: Dict[str, Any], exam_config: Dict[str, Any]) -> Dict[str, Any]:
        answer_key = exam_config.get("answer_key", {})
        marks_correct = float(exam_config.get("marks_per_question", 1.0))
        marks_negative = max(0.0, float(exam_config.get("negative_marks", 0.0)))
        penalize_multiple = bool(exam_config.get("penalize_multiple", False))

        correct = 0
        wrong = 0
        unanswered = 0
        multiple_marked = 0
        uncertain = 0
        score = 0.0
        evaluation_details = {}

        for q_str, q_data in recognized_questions.items():
            status = q_data.get("question_status", "blank")
            detected = q_data.get("detected_answer")
            expected = answer_key.get(q_str, answer_key.get(str(q_str)))
            awarded = 0.0

            if status == "blank":
                unanswered += 1
                outcome = "unanswered"
            elif status == "multiple_marked":
                multiple_marked += 1
                outcome = "multiple_marked"
                if penalize_multiple:
                    awarded = -marks_negative
            elif status in ("uncertain", "invalid_mark"):
                uncertain += 1
                outcome = "uncertain" if status == "uncertain" else "invalid_mark"
            elif status in ("single_marked", "corrected"):
                if (isinstance(expected, str) and isinstance(detected, str)
                        and detected.strip().casefold() == expected.strip().casefold()):
                    correct += 1
                    outcome = "correct"
                    awarded = marks_correct
                else:
                    wrong += 1
                    outcome = "wrong"
                    awarded = -marks_negative
            else:
                outcome = "unknown"

            score += awarded
            evaluation_details[q_str] = {
                "detected": detected,
                "expected": expected,
                "outcome": outcome,
                "score_delta": awarded,
                "requires_review": q_data.get("requires_manual_review", False),
            }

        total_questions = len(recognized_questions)
        max_possible = float(total_questions * marks_correct)
        total_score = max(0.0, score)
        percentage = round((total_score / max_possible * 100), 2) if max_possible > 0 else 0.0

        return {
            "total_questions": total_questions,
            "correct_count": correct,
            "wrong_count": wrong,
            "unanswered_count": unanswered,
            "multiple_marked_count": multiple_marked,
            "uncertain_count": uncertain,
            "total_score": round(total_score, 2),
            "max_score": round(max_possible, 2),
            "percentage": percentage,
            "needs_manual_audit": (multiple_marked > 0 or uncertain > 0),
            "details": evaluation_details,
        }
