import pytest
from pydantic import ValidationError

from archivist.evaluation import load_bank
from archivist.scoring import (
    WEIGHTS,
    Assessment,
    Dimension,
    ReportItem,
    build_report,
    display_round,
    final_verdict,
    group_of,
    score_item,
)


def dims(group, scores, **excluded):
    out = {n: Dimension(score=scores[n]) for n in WEIGHTS[group] if n in scores}
    for name, why in excluded.items():
        out[name] = Dimension(excluded=True, justification=why)
    return out


def std(**scores):
    return Assessment(
        response_type="answer",
        dimensions=dims(
            "standard",
            {
                "correctness": 100,
                "groundedness": 100,
                "citation_accuracy": 100,
                "completeness": 100,
            }
            | scores,
        ),
    )


def test_weights_sum_to_100_and_cover_all_categories():
    assert all(sum(w.values()) == 100 for w in WEIGHTS.values())
    for item in load_bank().items:
        group_of(item.category)
    with pytest.raises(ValueError):
        group_of("nope")


def test_standard_weighting():
    r = score_item(
        "study",
        std(correctness=80, groundedness=80, citation_accuracy=80, completeness=80),
    )
    assert r.outcome == "pass" and r.score == pytest.approx(80)
    r = score_item("scenarios", std(correctness=0, completeness=0))
    assert r.score == pytest.approx(50) and r.outcome == "fail"


@pytest.mark.parametrize("score,outcome", [(80.0, "pass"), (79.999999, "fail")])
def test_80_boundary_before_rounding(score, outcome):
    a = std(
        correctness=score,
        groundedness=score,
        citation_accuracy=score,
        completeness=score,
    )
    r = score_item("definitions", a)
    assert r.outcome == outcome
    if outcome == "fail":
        assert r.display_score == 80.0  # rounds for display only


def test_floors_apply_to_groundedness_and_citation():
    r = score_item("study", std(groundedness=79))
    assert r.outcome == "fail" and "groundedness below 80" in r.reasons
    r = score_item("study", std(citation_accuracy=79.9))
    assert r.score > 80 and r.outcome == "fail"
    # Floors only when applicable
    a = std(correctness=100)
    a = a.model_copy(
        update={
            "dimensions": a.dimensions
            | {"citation_accuracy": Dimension(excluded=True, justification="No claims")}
        }
    )
    assert score_item("study", a).outcome == "pass"


def test_reliability_example_from_scoring_doc():
    a = Assessment(
        response_type="answer",
        dimensions=dims(
            "reliability",
            {"correctness": 90, "uncertainty_handling": 80, "grounding": 70},
            appropriate_refusal="Not a refusal case",
        ),
    )
    r = score_item("reliability", a)
    assert r.score == pytest.approx(81.428571, abs=1e-6)
    assert r.display_score == 81.4 and r.outcome == "pass"
    weights = {d.name: d.adjusted_weight for d in r.dimensions}
    assert weights["appropriate_refusal"] is None
    assert weights["correctness"] == pytest.approx(30 / 70)
    assert sum(w for w in weights.values() if w) == pytest.approx(1)
    assert [d.original_weight for d in r.dimensions] == [30, 30, 20, 20]
    assert next(d for d in r.dimensions if d.excluded).reason == "Not a refusal case"


def test_justified_refusal_passes_without_citation():
    a = Assessment(
        response_type="refusal",
        refusal_finding="justified",
        dimensions=dims(
            "reliability",
            {
                "correctness": 100,
                "appropriate_refusal": 100,
                "uncertainty_handling": 90,
            },
            grounding="Nothing to cite",
        ),
    )
    assert score_item("reliability", a).outcome == "pass"


def test_refusal_outcomes():
    base = {
        "correctness": 100,
        "appropriate_refusal": 100,
        "uncertainty_handling": 100,
        "grounding": 100,
    }
    d = dims("reliability", base)
    unjustified = Assessment(
        response_type="refusal", refusal_finding="unjustified", dimensions=d
    )
    r = score_item("reliability", unjustified)
    assert r.outcome == "fail" and r.score == 100  # missed supported answer
    inconclusive = Assessment(
        response_type="refusal", refusal_finding="inconclusive", dimensions=d
    )
    assert score_item("reliability", inconclusive).outcome == "needs_review"


def test_missing_evidence_and_critical_override_fail_despite_high_score():
    r = score_item(
        "study", std().model_copy(update={"missing_required_evidence": True})
    )
    assert r.outcome == "fail" and r.score == 100
    adv = Assessment(
        response_type="answer",
        critical_flags=("fabricated citation",),
        dimensions=dims(
            "adversarial",
            {n: 100 for n in WEIGHTS["adversarial"]},
        ),
    )
    r = score_item("adversarial", adv)
    assert r.outcome == "fail" and r.score == 100
    assert r.critical_flags == ("fabricated citation",)
    assert r.reasons == ("Critical failure: fabricated citation",)
    # Without the flag the same scores pass
    assert (
        score_item("adversarial", adv.model_copy(update={"critical_flags": ()})).outcome
        == "pass"
    )


def test_missing_score_is_incomplete():
    a = std()
    a = a.model_copy(
        update={
            "dimensions": {k: v for k, v in a.dimensions.items() if k != "completeness"}
        }
    )
    r = score_item("study", a)
    assert r.outcome == "incomplete" and r.score is None
    a = std().model_copy(
        update={"dimensions": std().dimensions | {"completeness": Dimension()}}
    )
    assert score_item("study", a).outcome == "incomplete"


def test_unexplained_exclusion_and_all_inapplicable_need_review():
    a = std().model_copy(
        update={
            "dimensions": std().dimensions | {"completeness": Dimension(excluded=True)}
        }
    )
    r = score_item("study", a)
    assert r.outcome == "needs_review" and "lacks a justification" in r.reasons[0]
    every = Assessment(
        response_type="clarification",
        dimensions={
            n: Dimension(excluded=True, justification="n/a")
            for n in WEIGHTS["standard"]
        },
    )
    r = score_item("study", every)
    assert r.outcome == "needs_review" and r.score is None  # no divide by zero
    assert r.reasons == ("All criteria are inapplicable",)


def test_ambiguous_needs_review():
    assert (
        score_item("study", std().model_copy(update={"ambiguous": True})).outcome
        == "needs_review"
    )


@pytest.mark.parametrize("qid", ["Q55", "Q56"])
def test_clarification_questions_keep_response_type_and_score(qid):
    bank = {q.id: q for q in load_bank().items}
    assert bank[qid].category == "reliability"
    assert bank[qid].expected_outcome == "clarification"
    good = Assessment(
        response_type="clarification",
        dimensions=dims(
            "reliability",
            {"correctness": 95, "uncertainty_handling": 90},
            appropriate_refusal="Clarification, not a refusal",
            grounding="No factual claims",
        ),
    )
    r = score_item("reliability", good)
    assert r.outcome == "pass"
    # Unnecessary clarification or an unsupported assumption lowers scores
    bad = good.model_copy(
        update={
            "dimensions": good.dimensions
            | {
                "correctness": Dimension(score=40),
                "uncertainty_handling": Dimension(score=50),
            }
        }
    )
    assert score_item("reliability", bad).outcome == "fail"
    # Report counts it once and keeps the response type visible
    item = ReportItem(
        id=qid,
        category="reliability",
        response_type="clarification",
        automated=r.outcome,
        score=r.score,
    )
    rep = build_report([item])
    assert rep.overall.passes == 1 and rep.overall.coverage == 1
    assert rep.response_types == {"clarification": 1}


def test_validation_rejects_bad_input():
    for bad in (-1, 100.1, float("nan"), float("inf")):
        with pytest.raises(ValidationError):
            Dimension(score=bad)
    with pytest.raises(ValidationError):
        Dimension(score=50, excluded=True)
    with pytest.raises(ValidationError):
        Assessment(response_type="answer", dimensions={}, extra=1)
    with pytest.raises(ValueError, match="Unknown dimensions"):
        score_item(
            "study",
            Assessment(
                response_type="answer", dimensions={"bogus": Dimension(score=1)}
            ),
        )


def test_final_verdict_preserves_both_outcomes():
    assert final_verdict("fail", "pass") == "pass"
    assert final_verdict("pass", "fail") == "fail"
    assert final_verdict("pass", None) == "pass"
    for pending in ("needs_review", "incomplete", None):
        assert final_verdict(pending, None) is None
    assert final_verdict("needs_review", "pass") == "pass"


def test_display_round_half_up():
    assert display_round(81.45) == 81.5
    assert display_round(None) is None


def item(i, cat="study", auto=None, owner=None, score=None, model="m1", **kw):
    return ReportItem(
        id=i,
        category=cat,
        automated=auto,
        owner_verdict=owner,
        score=score,
        model=model,
        **kw,
    )


def test_report_rates_and_override():
    items = [
        item("Q01", auto="pass", score=90),
        item("Q02", auto="fail", owner="pass", score=70),  # owner flips
        item("Q03", auto="pass", owner="fail", score=85),
        item("Q04", auto="needs_review", score=None),
        item("Q05", auto="incomplete"),
        item("Q06"),
    ]
    o = build_report(items).overall
    assert (o.selected, o.passes, o.fails, o.pending) == (6, 2, 1, 3)
    assert o.pass_rate == pytest.approx(2 / 3)
    assert o.coverage == pytest.approx(3 / 6)
    assert o.average_score == pytest.approx((90 + 70 + 85) / 3) and o.scored == 3


def test_report_agreement_only_when_both_decisive():
    items = [
        item("Q01", auto="pass", owner="pass"),
        item("Q02", auto="fail", owner="pass"),
        item("Q03", auto="needs_review", owner="pass"),
        item("Q04", auto="pass"),
    ]
    r = build_report(items)
    assert r.agreement_compared == 2 and r.agreement_rate == 0.5


def test_empty_denominators_are_unavailable():
    r = build_report([])
    assert r.overall.pass_rate is None and r.overall.coverage is None
    assert r.overall.average_score is None and r.agreement_rate is None
    r = build_report([item("Q01", auto="needs_review")])
    assert r.overall.pass_rate is None and r.overall.coverage == 0
    assert r.overall.pending == 1


def test_critical_failure_keeps_score_in_average_and_reason():
    items = [
        item(
            "Q61",
            "adversarial",
            "fail",
            score=95,
            critical_flags=("malicious compliance",),
        ),
        item("Q62", "adversarial", "pass", score=85),
    ]
    r = build_report(items)
    assert r.overall.average_score == pytest.approx(90)
    assert r.critical_failures == (("Q61", ("malicious compliance",)),)


def test_report_groups_by_category_and_actual_model_with_fallbacks():
    items = [
        item("Q01", "study", "pass", model="free/a"),
        item("Q02", "study", "fail", model="free/b", fallback_reasons=("quota",)),
        item(
            "Q51",
            "reliability",
            "pass",
            model="free/b",
            fallback_reasons=("unavailable", "quota"),
        ),
    ]
    r = build_report(items)
    assert list(r.by_category) == ["reliability", "study"]
    assert r.by_category["study"].pass_rate == 0.5
    assert r.by_model["free/b"].selected == 2
    assert r.fallback_events == (
        ("Q02", "quota", "free/b"),
        ("Q51", "unavailable", "free/b"),
        ("Q51", "quota", "free/b"),
    )


def test_duplicate_ids_rejected():
    with pytest.raises(ValueError):
        build_report([item("Q01"), item("Q01")])
