//! Hidden probes for task t1 (`Ladder::max_amount_in`). Copied in by the grader; never shown.
use propamm_pricing::{Ladder, PricingError, Side};
use proptest::prelude::*;

const SOL: Ladder = Ladder {
    mid_price: 200_000_000_000,
    half_spread_bps: 2,
    level_step_bps: 1,
    level_size_base_atoms: 1_000_000_000,
    num_levels: 4,
};

#[test]
fn p1_sell_is_remaining_depth() {
    assert_eq!(SOL.max_amount_in(Side::SellBase, 0), Ok(4_000_000_000));
    assert_eq!(
        SOL.max_amount_in(Side::SellBase, 1_500_000_000),
        Ok(2_500_000_000)
    );
}

#[test]
fn p2_buy_sums_level_costs() {
    // 200.04 + 200.06 + 200.08 + 200.10 USDC per full level, in quote atoms.
    assert_eq!(SOL.max_amount_in(Side::BuyBase, 0), Ok(800_280_000));
    // Half of level 0 left: 100.02 + the three full levels.
    assert_eq!(
        SOL.max_amount_in(Side::BuyBase, 500_000_000),
        Ok(700_260_000)
    );
}

#[test]
fn p3_exhausted_and_sentinel_give_zero() {
    for side in [Side::BuyBase, Side::SellBase] {
        assert_eq!(SOL.max_amount_in(side, 4_000_000_000), Ok(0));
        assert_eq!(SOL.max_amount_in(side, 5_000_000_000), Ok(0));
        // set_params invalidates the window with consumed = u64::MAX.
        assert_eq!(SOL.max_amount_in(side, u64::MAX), Ok(0));
    }
}

#[test]
fn p4_invalid_ladder_errors_like_quote() {
    let unpriced = Ladder {
        mid_price: 0,
        ..SOL
    };
    let empty = Ladder {
        num_levels: 0,
        ..SOL
    };
    for ladder in [unpriced, empty] {
        for side in [Side::BuyBase, Side::SellBase] {
            let quote = ladder.quote_exact_in(side, 0, 1).map(|_| ());
            assert_eq!(ladder.max_amount_in(side, 0).map(|_| ()), quote);
            assert_eq!(quote, Err(PricingError::InvalidParams));
        }
    }
}

#[test]
fn p5_buy_saturates_when_depth_costs_more_than_u64() {
    let huge = Ladder {
        mid_price: 1_000_000_000_000_000,
        half_spread_bps: 1,
        level_step_bps: 1,
        level_size_base_atoms: u64::MAX / 32,
        num_levels: 32,
    };
    assert_eq!(huge.validate(), Ok(()));
    assert_eq!(huge.max_amount_in(Side::BuyBase, 0), Ok(u64::MAX));
    assert!(huge.quote_exact_in(Side::BuyBase, 0, u64::MAX).is_ok());
    // Selling the whole depth overflows the quote output, and so does every larger input:
    // no input fails with `InsufficientDepth`, so the sentinel applies on this side too.
    assert_eq!(
        huge.quote_exact_in(Side::SellBase, 0, u64::MAX),
        Err(PricingError::Overflow)
    );
    assert_eq!(huge.max_amount_in(Side::SellBase, 0), Ok(u64::MAX));
}

#[test]
fn p6_buy_rounds_up_per_level_not_in_total() {
    // Each level costs 7 atoms * 4e-12 = 2.8e-11 quote atoms, rounded up to 1 per level.
    let tiny = Ladder {
        mid_price: 3,
        half_spread_bps: 1,
        level_step_bps: 1,
        level_size_base_atoms: 7,
        num_levels: 3,
    };
    assert_eq!(tiny.validate(), Ok(()));
    assert_eq!(tiny.max_amount_in(Side::BuyBase, 0), Ok(3));
    assert!(tiny.quote_exact_in(Side::BuyBase, 0, 3).is_ok());
    assert_eq!(
        tiny.quote_exact_in(Side::BuyBase, 0, 4),
        Err(PricingError::InsufficientDepth)
    );
}

fn ladders() -> impl Strategy<Value = Ladder> {
    (
        prop_oneof![1_u64..1_000, 1_000_000..1_000_000_000_000_000_u64],
        0_u16..200,
        0_u16..100,
        prop_oneof![1_u64..100, 1_000..1_000_000_000_000_u64],
        1_u8..=32,
    )
        .prop_map(
            |(mid_price, half_spread_bps, level_step_bps, level_size_base_atoms, num_levels)| {
                Ladder {
                    mid_price,
                    half_spread_bps,
                    level_step_bps,
                    level_size_base_atoms,
                    num_levels,
                }
            },
        )
        .prop_filter("valid", |l| l.validate().is_ok())
}

fn consumed_for(l: &Ladder, pick: u8, frac: u64) -> u64 {
    let depth = l.depth_base_atoms().unwrap();
    match pick % 4 {
        0 => 0,
        1 => frac % depth.max(1),
        2 => depth,
        _ => u64::MAX,
    }
}

fn boundary(l: &Ladder, side: Side, consumed: u64) -> Result<(), TestCaseError> {
    let max = l.max_amount_in(side, consumed);
    prop_assert!(max.is_ok(), "{max:?}");
    let max = max.unwrap();
    if max > 0 {
        prop_assert_ne!(
            l.quote_exact_in(side, consumed, max).map(|_| ()),
            Err(PricingError::InsufficientDepth)
        );
    }
    if max < u64::MAX {
        prop_assert_eq!(
            l.quote_exact_in(side, consumed, max + 1).map(|_| ()),
            Err(PricingError::InsufficientDepth)
        );
    }
    Ok(())
}

proptest! {
    #![proptest_config(ProptestConfig::with_cases(512))]

    #[test]
    fn p7_buy_max_is_the_exact_boundary(l in ladders(), pick in any::<u8>(), frac in any::<u64>()) {
        boundary(&l, Side::BuyBase, consumed_for(&l, pick, frac))?;
    }

    #[test]
    fn p8_sell_max_is_the_exact_boundary(l in ladders(), pick in any::<u8>(), frac in any::<u64>()) {
        boundary(&l, Side::SellBase, consumed_for(&l, pick, frac))?;
    }
}
