//! Hidden probes for task t1 (WASM `max_amount_in`). Copied in by the grader; never shown.
use propamm_client::MARKET_DISCRIMINATOR;
use propamm_pricing::{MarketState, Side};

fn account(state: &MarketState) -> Vec<u8> {
    let mut data = MARKET_DISCRIMINATOR.to_vec();
    data.extend_from_slice(bytemuck::bytes_of(state));
    data
}

fn state() -> MarketState {
    let mut s: MarketState = bytemuck::Zeroable::zeroed();
    s.mid_price = 200_000_000_000;
    s.half_spread_bps = 2;
    s.level_step_bps = 1;
    s.level_size_base_atoms = 1_000_000_000;
    s.num_levels = 4;
    s.max_age_slots = 20;
    s.max_move_bps = 100;
    s.ask_consumed_base_atoms = 1_500_000_000;
    s.bid_consumed_base_atoms = 250_000_000;
    s
}

#[test]
fn p9_wasm_uses_the_side_counter() {
    let s = state();
    let data = account(&s);
    let ladder = s.ladder();
    assert_eq!(
        propamm_wasm::max_amount_in(&data, "buy"),
        Ok(ladder
            .max_amount_in(Side::BuyBase, s.ask_consumed_base_atoms)
            .unwrap())
    );
    assert_eq!(
        propamm_wasm::max_amount_in(&data, "sell"),
        Ok(ladder
            .max_amount_in(Side::SellBase, s.bid_consumed_base_atoms)
            .unwrap())
    );
    assert_eq!(
        propamm_wasm::max_amount_in(&data, "sell"),
        Ok(3_750_000_000)
    );
}

#[test]
fn p10_wasm_reports_errors_by_name() {
    let data = account(&state());
    assert!(propamm_wasm::max_amount_in(&data, "sideways").is_err());
    assert_eq!(
        propamm_wasm::max_amount_in(&data[..40], "buy"),
        Err("WrongSize")
    );
    let mut unpriced = state();
    unpriced.mid_price = 0;
    assert_eq!(
        propamm_wasm::max_amount_in(&account(&unpriced), "buy"),
        Err("InvalidParams")
    );
}
