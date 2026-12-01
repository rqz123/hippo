"""Intent detection: rules first, the model only for the gap, and its answer checked."""

from unittest.mock import patch

from app.services import intent_service as I


def test_rules_answer_without_calling_the_model():
    with patch.object(I, "_llm_detect") as model:
        r = I.detect_intent("明天下午2点提醒我开会")
        assert r["intent"] == "add_reminder" and r["entities"]["text"] == "明天下午2点提醒我开会"
        assert I.detect_intent("spent $20 on groceries")["entities"]["amount"] == 20.0
        assert I.detect_intent("how much have I spent this month")["intent"] == "get_balance"
    assert not model.called


def test_model_entities_get_the_right_types():
    assert I._clean_entities({"amount": "8k", "short_id": "3", "title": 5, "date": ""}) == \
        {"amount": 8000.0, "short_id": 3, "title": "5"}
    assert I._to_amount("$20") == 20.0 and I._to_amount("3千") == 3000.0 and I._to_amount("abc") is None


def test_model_intent_is_checked_against_the_words():
    assert I._plausible("add_reminder", "met the architect today about the kitchen") == "add_thread"
    assert I._plausible("add_reminder", "remind me to call mom") == "add_reminder"
    assert I._plausible("get_schedule", "今天天气怎么样") == "none"
    assert I._plausible("add_expense", "yes") == "none"


def test_cancel_reminder_by_name_and_money_without_spending():
    assert I.detect_intent("cancel reminder quarterly_standup")["entities"]["title"] == "quarterly_standup"
    assert I.detect_intent("取消提醒3")["entities"]["title"] == "3"
    assert I._plausible("add_expense", "met the architect, he quoted $8k") == "add_thread"
    assert I._plausible("add_expense", "lunch cost 20") == "add_expense"


def test_short_answers_are_not_turned_into_notes():
    assert I._plausible("add_reminder", "yes") == "none"
    from app.services.dispatch_service import _is_likely_entity_only
    assert _is_likely_entity_only("yes") and _is_likely_entity_only("好的") and _is_likely_entity_only("15块")
    assert not _is_likely_entity_only("remind me tomorrow")
