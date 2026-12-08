import pytest
from pydantic import ValidationError

from slipbot.models import ParsedWager, WagerGrade
from slipbot.reconciliation import (
    ObservationSource,
    ReconciliationEvidence,
    WagerObservation,
    WagerReconciler,
    _trustworthy_id,
    finalize_wager,
)


def observation(
    observation_id: str,
    ordinal: int,
    *,
    bet_id: str | None = None,
    selection: str = "ML Yankees",
    stake: float = 1000,
    odds: int = 365,
) -> WagerObservation:
    # Mirrors the parser's overlapping screenshot chunks: six images per
    # request, two shared with the next request.
    return WagerObservation(
        observation_id=observation_id,
        source=ObservationSource(
            source_id=f"chunk-{ordinal}",
            kind="screenshot",
            ordinal=ordinal,
            frame_start=ordinal * 4,
            frame_end=ordinal * 4 + 5,
        ),
        wager=ParsedWager(
            selection=selection,
            stake=stake,
            odds=odds,
            bet_id=bet_id,
        ),
    )


def with_wager(item: WagerObservation, **updates) -> WagerObservation:
    return item.model_copy(update={"wager": item.wager.model_copy(update=updates)})


def reconcile(*observations: WagerObservation):
    return WagerReconciler().reconcile(ReconciliationEvidence(observations=observations))


def test_result_has_no_rejection_channel() -> None:
    result = reconcile(observation("only", 0))

    assert set(type(result).model_fields) == {"accepted", "diagnostics"}


def test_distinct_trustworthy_ids_preserve_identical_wagers() -> None:
    result = reconcile(
        observation("first", 0, bet_id="26309078033066608"),
        observation("second", 1, bet_id="26309078033306608"),
    )

    assert [decision.wager.bet_id for decision in result.accepted] == [
        "26309078033066608",
        "26309078033306608",
    ]


def test_malformed_caesars_id_cannot_split_overlapping_views():
    observations = [observation('primary', 0), observation('audit', 1)]
    ids = ['78219b73-7c87-11f1-adc9-5f5164e613377',
           '78219b73-7c87-11f1-adc9-5f164e613377']
    for item, identifier in zip(observations, ids, strict=True):
        item.wager.book_code = 'CZR'
        item.wager.bet_id = identifier
    result = reconcile(*observations)
    assert len(result.accepted) == 1
    assert result.accepted[0].wager.bet_id == ids[1]


@pytest.mark.parametrize(
    "bet_id",
    (
        "78219b73-7c87-11f1-adc9-5f164e613377",
        # UUID v1 time-high groups roll from 11f1 to 11f2 in late 2026.
        "78219b73-e1a0-11f2-adc9-5f164e613377",
        "78219b73-e1a0-1abc-adc9-5f164e613377",
    ),
)
def test_caesars_version_one_uuids_are_trustworthy(bet_id: str) -> None:
    assert _trustworthy_id(bet_id, "CZR")


@pytest.mark.parametrize(
    "bet_id",
    (
        "78219b73-7c87-41f1-adc9-5f164e613377",
        "78219b73-7c87-11f1-adc9-5f5164e613377",
    ),
)
def test_caesars_non_version_one_or_malformed_ids_are_not_trustworthy(bet_id: str) -> None:
    assert not _trustworthy_id(bet_id, "CZR")


def test_distinct_caesars_11f2_ids_keep_identical_tickets_separate() -> None:
    first = with_wager(
        observation("first", 0, bet_id="6a1d38d3-0a10-11f2-bf2e-cf1c2c2783fc"),
        book_code="CZR",
    )
    second = with_wager(
        observation("second", 1, bet_id="a01c22e3-0a10-11f2-bf2e-cf1c2c2783fc"),
        book_code="CZR",
    )

    result = reconcile(first, second)

    assert [decision.wager.bet_id for decision in result.accepted] == [
        "6a1d38d3-0a10-11f2-bf2e-cf1c2c2783fc",
        "a01c22e3-0a10-11f2-bf2e-cf1c2c2783fc",
    ]


@pytest.mark.parametrize(
    "bet_id",
    (
        "us-nc:01aaaaaaaaaaaaaaaaaaaaaaaa",
        "0/1234567/0000002",
    ),
)
def test_fanduel_ids_merge_nonadjacent_views(bet_id: str) -> None:
    first = with_wager(observation("open-view", 0, bet_id=bet_id), book_code="FD")
    settled = with_wager(
        observation("settled-view", 4, bet_id=bet_id),
        book_code="FD",
        grade=WagerGrade.WON,
    )

    result = reconcile(first, settled)

    assert len(result.accepted) == 1
    assert result.accepted[0].wager.bet_id == bet_id
    assert result.accepted[0].wager.grade is WagerGrade.WON
    assert result.accepted[0].observation_ids == ("open-view", "settled-view")


def test_overlapping_views_merge_when_one_id_is_missing() -> None:
    result = reconcile(
        observation("first-view", 0, bet_id=None),
        observation("overlap-view", 1, bet_id="26309078033066608"),
    )

    assert len(result.accepted) == 1
    assert result.accepted[0].wager.bet_id == "26309078033066608"
    assert result.accepted[0].observation_ids == ("first-view", "overlap-view")


def test_missing_odds_are_accepted_with_a_note() -> None:
    item = with_wager(observation("missing-odds", 0), odds=None)

    result = reconcile(item)

    assert len(result.accepted) == 1
    decision = result.accepted[0]
    assert decision.wager.odds is None
    assert decision.wager.selection == "ml yankees"
    assert decision.notes["odds"] == "odds not visible"
    assert decision.observation_ids == ("missing-odds",)


def test_partial_five_leg_parlay_keeps_count_and_readable_legs() -> None:
    item = with_wager(
        observation(
            "partial-five-leg",
            0,
            selection="ML Yankees, ML Braves, ML Padres",
            odds=336,
        ),
        expected_leg_count=5,
    )

    decision = reconcile(item).accepted[0]

    assert decision.wager.selection == "5-leg parlay: ml yankees, ml braves, ml padres"
    assert decision.notes["selection"] == "only 3 of 5 legs readable"


def test_incomplete_four_leg_parlay_is_accepted_with_a_note() -> None:
    item = with_wager(
        observation(
            "partial-four-leg",
            0,
            selection="ML Yankees, ML Braves, ML Padres",
            odds=300,
        ),
        expected_leg_count=4,
    )

    result = reconcile(item)

    assert len(result.accepted) == 1
    decision = result.accepted[0]
    assert decision.wager.selection == "4-leg parlay: ml yankees, ml braves, ml padres"
    assert decision.wager.stake == 1000
    assert decision.wager.odds == 300
    assert decision.notes["selection"] == "only 3 of 4 legs readable"


def test_conflicting_core_fields_tie_goes_to_latest_reading_with_a_note() -> None:
    result = reconcile(
        observation("first-reading", 0, bet_id="26309078033066608", selection="ML Yankees"),
        observation("later-reading", 1, bet_id="26309078033066608", selection="ML Brewers"),
    )

    assert len(result.accepted) == 1
    decision = result.accepted[0]
    assert decision.wager.selection == "ml brewers"
    assert decision.conflicts == ("selection",)
    note = decision.notes["selection"]
    assert note.startswith("readings disagreed (") and note.endswith("); check")
    assert "ml yankees" in note and "ml brewers" in note
    assert decision.observation_ids == ("first-reading", "later-reading")


def test_tie_break_uses_highest_ordinal_not_evidence_order() -> None:
    bet_id = "26309078033066608"
    later = observation("later", 3, bet_id=bet_id, odds=-365)
    earlier = observation("earlier", 1, bet_id=bet_id, odds=365)

    decision = reconcile(later, earlier).accepted[0]

    assert decision.wager.odds == -365
    assert "odds" in decision.notes
    assert "readings disagreed" in decision.notes["odds"]


def test_majority_wins_but_an_outvoted_reading_still_gets_a_note() -> None:
    bet_id = "26309078033066608"
    result = reconcile(
        observation("primary", 0, bet_id=bet_id, selection="ML Yankees"),
        observation("audit", 1, bet_id=bet_id, selection="ML Brewers"),
        observation("third-view", 2, bet_id=bet_id, selection="ML Yankees"),
    )

    decision = result.accepted[0]
    assert decision.wager.selection == "ml yankees"
    assert decision.notes["selection"] == "readings disagreed (ml yankees vs ml brewers); check"


def test_repeated_audit_of_same_pixels_cannot_outvote_another_view() -> None:
    primary = observation("primary", 0, bet_id="26309078033066608")
    audit = primary.model_copy(update={
        "observation_id": "audit",
        "source": primary.source.model_copy(update={
            "source_id": "audit", "kind": "fallback_audit", "ordinal": 1,
        }),
    })
    other = observation("other", 2, bet_id="26309078033066608", selection="ML Brewers")

    decision = reconcile(primary, audit, other).accepted[0]

    # Two readings of the same frames are one vote, so this is a 1-1 tie that
    # the latest view breaks -- not a 2-1 majority for the repeated reading.
    assert decision.wager.selection == "ml brewers"
    assert "readings disagreed" in decision.notes["selection"]


def test_non_cash_reading_is_kept_and_marks_the_merged_bet_bonus() -> None:
    bet_id = "26309078033066608"
    cash = observation("cash", 0, bet_id=bet_id)
    bonus = with_wager(observation("bonus", 1, bet_id=bet_id), is_cash=False)

    result = reconcile(cash, bonus)

    assert len(result.accepted) == 1
    assert result.accepted[0].wager.is_cash is False


def test_lone_bonus_card_is_accepted() -> None:
    result = reconcile(with_wager(observation("bonus", 0), is_cash=False))

    assert len(result.accepted) == 1
    assert result.accepted[0].wager.is_cash is False


def test_malformed_caesars_uuid_is_discarded_not_used_as_identity() -> None:
    malformed = "12345678-1234-9999-1234-123456789abc"
    first = with_wager(observation("first", 0, bet_id=malformed), book_code="CZR")
    second = with_wager(observation("second", 1, bet_id=None), book_code="CZR")

    result = reconcile(first, second)

    assert len(result.accepted) == 1
    assert result.accepted[0].wager.bet_id is None


def test_obvious_team_name_expansion_is_not_a_selection_conflict() -> None:
    bet_id = "26309078033066608"
    result = reconcile(
        observation("short", 0, bet_id=bet_id, selection="ML Yankees"),
        observation("expanded", 1, bet_id=bet_id, selection="ML New York Yankees"),
    )

    decision = result.accepted[0]
    assert decision.wager.selection == "ml new york yankees"
    assert "selection" not in decision.notes


def test_accepted_wager_retains_field_provenance() -> None:
    decision = reconcile(
        observation("primary", 0, bet_id=None),
        observation("audit", 1, bet_id="26309078033066608"),
    ).accepted[0]

    provenance = {item.field: item for item in decision.field_provenance}
    assert provenance["selection"].observation_ids == ("primary", "audit")
    assert provenance["stake"].observation_ids == ("primary", "audit")
    assert provenance["odds"].observation_ids == ("primary", "audit")
    assert provenance["bet_id"].observation_ids == ("audit",)


def test_targeted_audit_can_replace_an_incomplete_primary_selection() -> None:
    bet_id = "26309078033066608"
    primary = with_wager(
        observation("primary", 0, bet_id=bet_id, selection="Under 5.5"),
        uncertain_fields=["selection"],
    )
    audit = observation("audit", 1, bet_id=bet_id, selection="u5.5 White Sox/Yankees")
    audit = audit.model_copy(update={
        "source": audit.source.model_copy(update={"source_id": "audit", "kind": "fallback_audit"})
    })

    decision = reconcile(primary, audit).accepted[0]

    assert decision.wager.selection == "u5.5 white sox/yankees"
    assert "selection" not in decision.notes


def test_targeted_audit_outweighs_one_uncertain_primary_text_reading() -> None:
    bet_id = "26309078033066608"
    primary = with_wager(
        observation("primary", 0, bet_id=bet_id, selection="ML Brewers"),
        uncertain_fields=["selection"],
    )
    audit = observation("audit", 1, bet_id=bet_id, selection="ML Yankees")
    audit = audit.model_copy(update={
        "source": audit.source.model_copy(update={"source_id": "audit", "kind": "fallback_audit"})
    })

    decision = reconcile(primary, audit).accepted[0]

    assert decision.wager.selection == "ml yankees"
    assert "selection" not in decision.notes


def test_overlapping_audit_enriches_no_id_partial_selection() -> None:
    primary = observation("primary", 0, selection="Under 5.5", stake=2000, odds=-135)
    audit = observation("audit", 1, selection="u5.5 White Sox/Yankees", stake=2000, odds=-135)
    audit = audit.model_copy(update={
        "source": audit.source.model_copy(update={"kind": "fallback_audit"})
    })

    result = reconcile(primary, audit)

    assert len(result.accepted) == 1
    assert result.accepted[0].wager.selection == "u5.5 white sox/yankees"


def screenshot_observation(
    observation_id: str,
    screenshot_index: int,
    wager: ParsedWager,
) -> WagerObservation:
    return WagerObservation(
        observation_id=observation_id,
        source=ObservationSource(
            source_id=f"screenshot-{screenshot_index}",
            kind="screenshot",
            ordinal=screenshot_index,
            frame_start=screenshot_index,
            frame_end=screenshot_index,
        ),
        wager=wager,
    )


def test_adjacent_complete_identical_no_id_screenshots_stay_separate() -> None:
    wager = ParsedWager(selection="ML Yankees", stake=1000, odds=365)

    result = reconcile(
        screenshot_observation("first", 0, wager),
        screenshot_observation("second", 1, wager.model_copy()),
    )

    assert len(result.accepted) == 2


def test_adjacent_complementary_screenshot_views_merge() -> None:
    partial = ParsedWager(selection="ML Yankees", stake=1000, odds=365, event_date=None)
    complete = partial.model_copy(update={"event_date": "8/3/26", "bet_id": "26309078033066608"})

    result = reconcile(
        screenshot_observation("partial", 0, partial),
        screenshot_observation("complete", 1, complete),
    )

    assert len(result.accepted) == 1
    assert result.accepted[0].wager.event_date == "8/3/26"
    assert result.accepted[0].wager.bet_id == "26309078033066608"


def test_real_batch_partial_tigers_whitecaps_view_merges_into_identified_card() -> None:
    partial = observation(
        "chunk-10-partial", 10, selection="ML Tigers, ML 3W Whitecaps", stake=2500, odds=1090,
    )
    complete = observation(
        "chunk-11-complete",
        11,
        bet_id="26293829033316208",
        selection="ML Tigers, MLS Cup Whitecaps",
        stake=2500,
        odds=1090,
    )

    result = reconcile(partial, complete)

    assert len(result.accepted) == 1
    assert result.accepted[0].wager.selection == "ml tigers, mls cup whitecaps"
    assert result.accepted[0].wager.bet_id == "26293829033316208"


def test_conflicting_settled_grades_are_blank_and_reported() -> None:
    bet_id = "26309078033066608"
    won = with_wager(observation("won-view", 0, bet_id=bet_id), grade=WagerGrade.WON)
    lost = with_wager(observation("lost-view", 1, bet_id=bet_id), grade=WagerGrade.LOST)

    result = reconcile(won, lost)

    assert result.accepted[0].wager.grade is None
    assert result.diagnostics[0].field == "grade"
    assert result.diagnostics[0].observation_ids == ("won-view", "lost-view")


def test_same_source_complete_identical_no_id_wagers_stay_separate() -> None:
    wager = ParsedWager(selection="ML Yankees", stake=1000, odds=365)
    source = ObservationSource(
        source_id="one-image", kind="screenshot", ordinal=0, frame_start=0, frame_end=0,
    )

    result = reconcile(
        WagerObservation(observation_id="first-card", source=source, wager=wager),
        WagerObservation(observation_id="second-card", source=source, wager=wager.model_copy()),
    )

    assert len(result.accepted) == 2


def test_duplicate_observation_ids_are_invalid_evidence() -> None:
    with pytest.raises(ValidationError, match="observation IDs must be unique"):
        ReconciliationEvidence(
            observations=(
                observation("duplicate", 0),
                observation("duplicate", 1),
            )
        )


# --- finalize_wager: infer instead of reject ---------------------------------


def complete(**updates) -> ParsedWager:
    base = ParsedWager(event_date="8/3/26", selection="ml yankees", stake=1000, odds=365)
    return base.model_copy(update=updates)


def test_finalize_leaves_a_clean_wager_without_notes() -> None:
    wager, notes = finalize_wager(complete())

    assert notes == {}
    assert wager.selection == "ml yankees"


def test_finalize_missing_selection_becomes_question_mark() -> None:
    wager, notes = finalize_wager(complete(selection=None))

    assert wager.selection == "[?]"
    assert notes == {"selection": "selection not readable"}


def test_finalize_bare_parlay_label_is_kept_with_its_leg_count() -> None:
    wager, notes = finalize_wager(complete(selection="3 leg sgp stack"))

    assert wager.selection == "3-leg parlay"
    assert wager.expected_leg_count == 3
    assert notes["selection"] == "3-leg parlay; legs not readable"


def test_finalize_two_leg_parlay_with_one_readable_leg() -> None:
    wager, notes = finalize_wager(
        complete(selection="o0.5 turner hits, [?]", expected_leg_count=2,
                 uncertain_fields=["selection"])
    )

    # Every leg seen is shown, including the placeholder, so the row can be
    # finished by hand; the note counts only the readable legs.
    assert wager.selection == "2-leg parlay: o0.5 turner hits, [?]"
    assert notes["selection"] == "only 1 of 2 legs readable"
    # The note replaces the uncertainty flag; the row is not double-reported.
    assert "selection" not in wager.uncertain_fields


def test_finalize_partial_parlay_keeps_cropped_moneyline_placeholder() -> None:
    wager, notes = finalize_wager(
        complete(selection="ml chiefs, ml ?", expected_leg_count=3)
    )

    assert wager.selection == "3-leg parlay: ml chiefs, ml ?"
    assert notes["selection"] == "only 1 of 3 legs readable"


def test_finalize_parlay_with_no_readable_legs() -> None:
    wager, notes = finalize_wager(complete(selection="[?], [?]", expected_leg_count=2))

    assert wager.selection == "2-leg parlay: [?], [?]"
    assert notes["selection"] == "2-leg parlay; legs not readable"


def test_finalize_generic_label_with_known_leg_count_is_not_a_leg() -> None:
    wager, notes = finalize_wager(complete(selection="3 leg sgp stack", expected_leg_count=3))

    assert wager.selection == "3-leg parlay"
    assert notes["selection"] == "3-leg parlay; legs not readable"


def test_finalize_more_legs_than_the_card_title_is_noted() -> None:
    wager, notes = finalize_wager(complete(selection="ml a, ml b, ml c", expected_leg_count=2))

    assert wager.selection == "ml a, ml b, ml c"
    assert notes["selection"] == "card says 2 legs but 3 were read; check"


@pytest.mark.parametrize(
    ("selection", "evidence", "note"),
    (
        ("ml ?", "", "selected side cut off in the screenshot"),
        ("o0.5 turner hits, [?]", "", "part of the selection unreadable"),
        ("o/u10.5 athletics/tigers", "", "over/under side unclear"),
        ("ml czech republic, ml italy", "flag-only country icons",
         "team read from flags only; check"),
    ),
)
def test_finalize_partial_selections_are_kept_with_a_note(selection, evidence, note) -> None:
    wager, notes = finalize_wager(complete(selection=selection, evidence=evidence))

    assert wager.selection == selection
    assert notes["selection"] == note


def test_finalize_uncertain_selection_is_noted() -> None:
    _wager, notes = finalize_wager(complete(uncertain_fields=["selection"]))

    assert notes == {"selection": "selection unclear; check"}


def test_finalize_missing_and_uncertain_numbers_and_date_are_noted() -> None:
    _wager, missing = finalize_wager(complete(stake=None, odds=None, event_date=None))
    _wager, unclear = finalize_wager(
        complete(uncertain_fields=["stake", "odds", "event_date"])
    )

    assert missing == {
        "stake": "stake not visible",
        "odds": "odds not visible",
        "event_date": "date not visible",
    }
    assert unclear == {
        "stake": "stake unclear; check",
        "odds": "odds unclear; check",
        "event_date": "date unclear; check",
    }


def test_reconciler_applies_finalize_notes() -> None:
    item = with_wager(observation("no-selection", 0), selection=None, odds=None)

    decision = reconcile(item).accepted[0]

    assert decision.wager.selection == "[?]"
    assert decision.notes["selection"] == "selection not readable"
    assert decision.notes["odds"] == "odds not visible"


@pytest.mark.parametrize("selection", ["u5.5", "under 5.5", "o6.5"])
def test_finalize_bare_total_without_matchup_is_noted(selection):
    wager, notes = finalize_wager(complete(selection=selection))
    assert wager.selection == selection
    assert notes["selection"] == "total is missing its matchup; check"


def _pass(observation_id: str, source_id: str, ordinal: int, **fields) -> WagerObservation:
    """A reading from one pass over frames 0-5 (primary, fallback or audit)."""
    return WagerObservation(
        observation_id=observation_id,
        source=ObservationSource(source_id=source_id, kind="screenshot", ordinal=ordinal,
                                 frame_start=0, frame_end=5),
        wager=ParsedWager(**{"selection": "ML Duke", "stake": 500, "odds": 330, **fields}),
    )


def test_two_passes_misreading_one_number_are_one_card_with_a_note() -> None:
    result = reconcile(
        _pass("primary", "chunk-1-screenshot-0", 0, odds=-110, selection="u52.5 a/b"),
        _pass("fallback", "chunk-1-fallback_audit-1", 1, odds=-112, selection="u52.5 a/b"),
    )
    [decision] = result.accepted
    assert decision.wager.odds == -112
    assert "readings disagreed" in decision.notes["odds"]


def test_one_pass_showing_two_lines_of_the_same_bet_keeps_both() -> None:
    result = reconcile(
        _pass("p1", "chunk-1-screenshot-0", 0, odds=330),
        _pass("p2", "chunk-1-screenshot-0", 1, odds=350),
        _pass("f1", "chunk-1-fallback_audit-1", 2, odds=330),
        _pass("f2", "chunk-1-fallback_audit-1", 3, odds=350),
    )
    assert sorted(decision.wager.odds for decision in result.accepted) == [330, 350]
    assert all("odds" not in decision.notes for decision in result.accepted)


def test_readings_differing_in_stake_and_odds_are_different_bets() -> None:
    result = reconcile(
        _pass("primary", "chunk-1-screenshot-0", 0, stake=500, odds=330),
        _pass("fallback", "chunk-1-fallback_audit-1", 1, stake=200, odds=150),
    )
    assert len(result.accepted) == 2


def test_a_re_read_of_the_same_screenshots_does_not_clear_doubt() -> None:
    doubtful = _pass("primary", "chunk-1-screenshot-0", 0, odds=-165,
                     uncertain_fields=["odds"])
    echo = _pass("fallback", "chunk-1-fallback_audit-1", 1, odds=-165)
    [decision] = reconcile(doubtful, echo).accepted
    assert decision.notes["odds"] == "odds unclear; check"


def test_another_screenshot_confirming_the_value_clears_doubt() -> None:
    doubtful = _pass("primary", "chunk-1-screenshot-0", 0, odds=-165,
                     uncertain_fields=["odds"])
    other_view = WagerObservation(
        observation_id="next", source=ObservationSource(
            source_id="chunk-2-screenshot-0", kind="screenshot", ordinal=100_000,
            frame_start=4, frame_end=9),
        wager=ParsedWager(selection="ML Duke", stake=500, odds=-165))
    [decision] = reconcile(doubtful, other_view).accepted
    assert "odds" not in decision.notes


def test_printed_payout_that_disagrees_with_stake_and_odds_gets_a_note() -> None:
    # $500 at +330 wins $1,650. A slip printing "To Win $165" means a misread.
    [ok] = reconcile(_pass("p", "s-0", 0, to_win=1650)).accepted
    assert "odds" not in ok.notes
    [paid] = reconcile(_pass("p", "s-0", 0, payout=2150)).accepted
    assert "odds" not in paid.notes
    [bad] = reconcile(_pass("p", "s-0", 0, to_win=165)).accepted
    assert "to win ($165.00)" in bad.notes["odds"]


def test_unclear_result_and_cash_out_are_noted() -> None:
    result = reconcile(
        _pass("primary", "chunk-1-screenshot-0", 0, grade="Y"),
        _pass("fallback", "chunk-1-fallback_audit-1", 1, grade="N"),
    )
    [decision] = result.accepted
    assert decision.wager.grade is None
    assert "result unclear" in decision.notes["selection"]
    [cashed] = reconcile(_pass("p", "s-0", 0, cashed_out=True)).accepted
    assert "cashed out" in cashed.notes["selection"]
