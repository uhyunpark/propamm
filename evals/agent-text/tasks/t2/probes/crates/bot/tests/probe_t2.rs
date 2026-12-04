//! Hidden probes for task t2 (confidence gate in the publish policy). Copied in by the grader.
use propamm_bot::publish::{Decision, Evaluation, Hold, Inputs, PolicyParams, Publisher};

const MID: u64 = 200_000_000_000;
const MAX_CONF: f64 = 5.0;

fn publisher() -> Publisher {
    Publisher::new(PolicyParams {
        threshold_bps: 1.0,
        heartbeat_slots: 10,
        clamp_warn_slots: 5,
        max_state_age_ms: 6_000,
        max_conf_bps: MAX_CONF,
    })
}

fn above(bps: u64) -> u64 {
    MID + MID / 10_000 * bps
}

fn inputs(slot: u64, target: Option<u64>, conf_bps: f64) -> Inputs {
    Inputs {
        slot,
        target,
        conf_bps,
        onchain_mid: MID,
        last_update_slot: slot - 1,
        state_age_ms: 0,
        max_move_bps: 100,
        paused: false,
        pending: false,
    }
}

fn eval(i: &Inputs) -> Evaluation {
    publisher().evaluate(i)
}

fn sends(e: &Evaluation) -> bool {
    matches!(e.decision, Decision::Send { .. })
}

#[test]
fn p1_tight_confidence_sends() {
    assert!(sends(&eval(&inputs(100, Some(above(5)), 1.0))));
    assert!(sends(&eval(&inputs(100, Some(above(5)), 0.0))));
}

#[test]
fn p2_confidence_at_the_limit_sends() {
    assert!(sends(&eval(&inputs(100, Some(above(5)), MAX_CONF))));
}

#[test]
fn p3_wide_confidence_holds() {
    assert_eq!(
        eval(&inputs(100, Some(above(5)), MAX_CONF + 0.1)).decision,
        Decision::Hold(Hold::LowConfidence)
    );
}

#[test]
fn p4_wide_confidence_blocks_the_heartbeat() {
    // Target equals the on-chain mid, but the last update is 20 slots old: heartbeat due.
    let mut i = inputs(100, Some(MID), 50.0);
    i.last_update_slot = 80;
    assert_eq!(eval(&i).decision, Decision::Hold(Hold::LowConfidence));
    i.conf_bps = 0.0;
    assert!(
        sends(&eval(&i)),
        "heartbeat must still fire with tight confidence"
    );
}

#[test]
fn p5_halt_takes_precedence() {
    assert_eq!(
        eval(&inputs(100, None, 50.0)).decision,
        Decision::Hold(Hold::Halted)
    );
}

#[test]
fn p6_nan_confidence_never_sends() {
    let mut i = inputs(100, Some(above(5)), f64::NAN);
    assert!(!sends(&eval(&i)));
    i.last_update_slot = 80;
    assert!(!sends(&eval(&i)));
}

#[test]
fn p7_infinite_confidence_holds() {
    assert_eq!(
        eval(&inputs(100, Some(above(5)), f64::INFINITY)).decision,
        Decision::Hold(Hold::LowConfidence)
    );
}

#[test]
fn p8_existing_rules_unchanged() {
    let mut p = publisher();
    p.record_sent(100);
    assert_eq!(
        p.evaluate(&inputs(100, Some(above(5)), 0.0)).decision,
        Decision::Hold(Hold::SameSlot)
    );
    assert!(sends(&p.evaluate(&inputs(101, Some(above(5)), 0.0))));
    let mut paused = inputs(102, Some(above(5)), 0.0);
    paused.paused = true;
    assert_eq!(
        p.evaluate(&paused).decision,
        Decision::Hold(Hold::NotTradable)
    );
    assert_eq!(
        p.evaluate(&inputs(103, Some(MID), 0.0)).decision,
        Decision::Hold(Hold::Quiet)
    );
}

#[test]
fn p9_low_confidence_resets_the_clamp_streak() {
    // Clamped at slots 1..=4, untrusted at 5, clamped again from 6. A streak that survived the
    // hold would warn at slot 7 (7 - 1 > 5); a reset one first warns at 12.
    let mut p = publisher();
    let far = above(500);
    for slot in 1..=4 {
        assert!(!p.evaluate(&inputs(slot, Some(far), 0.0)).clamp_warning);
    }
    assert_eq!(
        p.evaluate(&inputs(5, Some(far), 50.0)).decision,
        Decision::Hold(Hold::LowConfidence)
    );
    for slot in 6..=11 {
        assert!(
            !p.evaluate(&inputs(slot, Some(far), 0.0)).clamp_warning,
            "warned at slot {slot}"
        );
    }
    assert!(p.evaluate(&inputs(12, Some(far), 0.0)).clamp_warning);
}
