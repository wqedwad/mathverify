"""harness/scope_labels.py: the pre-registered scope labels (plan §2.6, panel F2)."""
from harness import scope_labels


def _it(i, cell, q):
    return {"id": i, "cell": cell, "question_tr": q}


def test_a_question_is_in_scope_only_when_hand_ir_decides_every_abc_item(monkeypatch):
    import mathverify.extract as ex
    monkeypatch.setattr(ex, "EXEMPLAR_IDS", frozenset({"e1"}))
    items = [_it("a1", "A", "q1"), _it("c1", "C", "q1"), _it("d1", "D", "q1"),
             _it("a2", "A", "q2"), _it("c2", "C", "q2"), _it("d2", "D", "q2"),
             _it("e1", "A", "q3"), _it("c3", "C", "q3")]          # q3 shares an exemplar's question: out of sample
    verdicts = {"a1": ("CORRECT", []), "c1": ("INCORRECT", []), "d1": ("INCORRECT", ["step_refuted"]),
                "a2": ("UNKNOWN", []), "c2": ("INCORRECT", []), "d2": ("CORRECT", [])}
    doc = scope_labels.compute(items, verdict_of=lambda it: verdicts[it["id"]])
    lab = doc["labels"]
    assert set(lab) == {"a1", "c1", "d1", "a2", "c2", "d2"} and doc["questions"] == 2
    assert lab["d1"]["in_scope"] and lab["d1"]["deterministic_step"] == "step_refuted"
    assert not lab["a2"]["in_scope"] and not lab["d2"]["in_scope"] and "a2:UNKNOWN" in lab["d2"]["reason"]
    assert lab["d2"]["deterministic_step"] == "answer_only"
    assert doc["in_scope"] == 3 and doc["d_items"] == 2 and doc["d_step_refuted"] == 1


def test_the_committed_file_covers_the_leak_free_sample():
    import json
    doc = json.loads(scope_labels.LABELS_PATH.read_text(encoding="utf-8"))
    assert doc["items"] == 139 and doc["questions"] == 44 and len(doc["labels"]) == 139
