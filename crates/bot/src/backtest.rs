//! Offline market-making backtest of the `PropAMM` ladder on recorded feeds.
//!
//! Two passes. Pass 1 replays the recording once through the v1 [`FairEngine`] and stores the
//! fair value on a 10 ms grid, the Binance perp book, the Binance perp prints and the mark stream.
//! Pass 2 runs the market slot by slot with the real pricing and publish code:
//! [`Ladder::quote_exact_in`] for every fill, [`Publisher`] for every update decision and the
//! bot's inventory skew. Everything is valued in USDC at the zero-latency fair value.
//!
//! Flows, in time order within a slot:
//! - organic: every Binance perp aggTrade sends `flow_share` of its size to the pool (a proxy for
//!   aggregator flow; it carries Binance's own information, so its markouts are real);
//! - arbitrage: at the end of the slot an arbitrageur who knows the fair value at that instant
//!   takes every level priced better than fair by more than `arb_cost_bps`.
//!
//! Then the hedger trades the Binance USDT perp when the net delta exceeds the threshold.

// Atoms, nanosecond spans and counts convert between integers and f64 here. Atom amounts are far
// below 2^52 (a 100 SOL vault is 1e11 atoms), so the casts are exact or harmless.
#![allow(
    clippy::cast_precision_loss,
    clippy::cast_possible_truncation,
    clippy::cast_sign_loss
)]

use std::collections::HashMap;
use std::collections::hash_map::Entry;
use std::fmt::Write as _;
use std::io::Write as _;
use std::path::PathBuf;

use propamm_pricing::{Fill, Ladder, PRICE_SCALE, PricingError, Side, is_fresh, mul_div_ceil};
use serde::Serialize;

use crate::fair::{FairEngine, FairParams};
use crate::parse::{Event, Feed, Parser, TakerSide};
use crate::publish::{
    Decimals, Decision, Hold, Inputs, PolicyParams, Publisher, base_value_share, price_to_usd,
    skew_bps, skewed_fair, ui_to_atoms, usd_to_price,
};
use crate::replay::Replay;
use crate::{BPS, NS_PER_MS, NS_PER_S};

/// Fair-value grid step.
const GRID_NS: u64 = 10 * NS_PER_MS;
/// SOL / USDC mint decimals.
const DEC: Decimals = Decimals { base: 9, quote: 6 };
const BASE_UNIT: f64 = 1e9;
const QUOTE_UNIT: f64 = 1e6;
/// Markout horizons.
const MARKOUT_S: [u64; 3] = [1, 10, 60];
/// A valuation may fall back to an older fair value up to this far (engine halted).
const FAIR_FALLBACK_NS: u64 = 10 * NS_PER_S;
/// The hedger does not trade on a perp book older than this.
const HEDGE_BOOK_MAX_AGE_NS: u64 = 2 * NS_PER_S;
/// Binance USDT-M funding times: every 8 h from 00:00 UTC.
const FUNDING_PERIOD_MS: u64 = 8 * 3_600_000;
const LAMPORTS_PER_SOL: f64 = 1e9;
/// Accounting identity tolerance in USD.
const IDENTITY_TOL: f64 = 1e-6;

/// Strategy and simulation parameters.
#[derive(Debug, Clone, Copy, Serialize)]
pub struct Params {
    pub slot_ms: u64,
    pub publish_latency_ms: u64,
    pub max_age_slots: u64,
    pub max_move_bps: u16,
    pub half_spread_bps: u16,
    pub level_step_bps: u16,
    pub num_levels: u8,
    pub level_size_sol: f64,
    pub threshold_bps: f64,
    pub heartbeat_slots: u64,
    pub update_cost_lamports: u64,
    pub inventory_sol: f64,
    pub skew_max_bps: f64,
    pub arb_cost_bps: f64,
    pub flow_share: f64,
    pub hedge_threshold_usd: f64,
    pub hedge_latency_ms: u64,
    pub hedge_fee_bps: f64,
    pub max_conf_bps: f64,
    pub hard_limit_usd: f64,
    pub kill_usd: f64,
}

impl Default for Params {
    fn default() -> Self {
        Self {
            slot_ms: 400,
            publish_latency_ms: 150,
            max_age_slots: 8,
            max_move_bps: 100,
            half_spread_bps: 2,
            level_step_bps: 1,
            num_levels: 4,
            level_size_sol: 25.0,
            threshold_bps: 1.0,
            heartbeat_slots: 4,
            update_cost_lamports: 11_300,
            inventory_sol: 100.0,
            skew_max_bps: 3.0,
            arb_cost_bps: 1.0,
            flow_share: 0.01,
            hedge_threshold_usd: 2_000.0,
            hedge_latency_ms: 50,
            hedge_fee_bps: 5.0,
            max_conf_bps: 5.0,
            hard_limit_usd: 10_000.0,
            kill_usd: 500.0,
        }
    }
}

#[derive(Debug, Clone)]
pub struct BacktestOptions {
    pub data: PathBuf,
    /// Unix seconds. Events before `from` still warm up the fair engine.
    pub from_s: Option<u64>,
    pub to_s: Option<u64>,
    pub warmup_s: u64,
    pub params: Params,
    pub csv: Option<PathBuf>,
    pub json: Option<PathBuf>,
}

/// A Binance perp aggTrade.
#[derive(Debug, Clone, Copy)]
pub struct Print {
    pub t: u64,
    pub size_sol: f64,
    pub taker_buy: bool,
}

/// A Binance perp mark-stream update.
#[derive(Debug, Clone, Copy)]
pub struct MarkPt {
    pub t: u64,
    pub mark: f64,
    pub rate: f64,
    pub next_funding_ms: u64,
}

/// Market data after pass 1. All series are in receive-time order.
#[derive(Debug, Default)]
pub struct Market {
    /// Time of `fair[0]`; `fair[i]` is the engine output at `grid_t0 + i * GRID_NS` using every
    /// event received at or before that time. NaN when halted.
    pub grid_t0: u64,
    pub fair: Vec<f64>,
    pub conf_bps: Vec<f64>,
    /// USDT per USDC (EMA), NaN before the first USDCUSDT quote.
    pub usdc: Vec<f64>,
    /// Binance perp book `(recv_ns, bid, ask)`.
    pub perp_book: Vec<(u64, f64, f64)>,
    pub prints: Vec<Print>,
    pub marks: Vec<MarkPt>,
    /// Simulated window.
    pub start_ns: u64,
    pub end_ns: u64,
    pub parse_errors: u64,
    pub skipped_lines: u64,
    /// Median `recv_ns - exchange time` of the Binance perp bookTicker feed.
    pub book_lag_ns: Option<i64>,
    /// Median `recv_ns - trade time` of the Binance perp aggTrade feed (before re-timing).
    pub trade_lag_ns: Option<i64>,
}

fn median(v: &mut [i64]) -> Option<i64> {
    if v.is_empty() {
        return None;
    }
    v.sort_unstable();
    Some(v[v.len() / 2])
}

impl Market {
    fn idx(&self, t: u64) -> Option<usize> {
        if t < self.grid_t0 {
            return None;
        }
        let i = ((t - self.grid_t0) / GRID_NS) as usize;
        (i < self.fair.len()).then_some(i)
    }

    /// Engine output as of `t` (at most one grid step old), `None` when halted.
    pub fn fair_at(&self, t: u64) -> Option<f64> {
        self.idx(t).map(|i| self.fair[i]).filter(|f| f.is_finite())
    }

    fn conf_at(&self, t: u64) -> Option<f64> {
        self.idx(t)
            .map(|i| self.conf_bps[i])
            .filter(|f| f.is_finite())
    }

    /// Fair value for valuation: the latest non-halted value at most `FAIR_FALLBACK_NS` old.
    fn value_fair(&self, t: u64) -> Option<f64> {
        let i = self.idx(t)?;
        let back = (FAIR_FALLBACK_NS / GRID_NS) as usize;
        (i.saturating_sub(back)..=i)
            .rev()
            .map(|j| self.fair[j])
            .find(|f| f.is_finite())
    }

    fn usdc_at(&self, t: u64) -> Option<f64> {
        let i = self.idx(t)?;
        let back = (FAIR_FALLBACK_NS / GRID_NS) as usize;
        (i.saturating_sub(back)..=i)
            .rev()
            .map(|j| self.usdc[j])
            .find(|f| f.is_finite() && *f > 0.0)
    }

    /// Last perp book at or before `t`.
    fn perp_book_at(&self, t: u64) -> Option<(u64, f64, f64)> {
        let i = self
            .perp_book
            .partition_point(|b| b.0 <= t)
            .checked_sub(1)?;
        Some(self.perp_book[i])
    }

    /// Last mark update at or before `t`.
    fn mark_at(&self, t: u64) -> Option<MarkPt> {
        let i = self.marks.partition_point(|m| m.t <= t).checked_sub(1)?;
        Some(self.marks[i])
    }
}

/// Pass 1: replay the recording into a [`Market`].
#[allow(clippy::too_many_lines)]
pub fn load_market(
    data: &std::path::Path,
    from_s: Option<u64>,
    to_s: Option<u64>,
    warmup_s: u64,
) -> anyhow::Result<Market> {
    let mut replay = Replay::open(data)?;
    let mut parsers: HashMap<&'static str, Parser> = HashMap::new();
    let mut engine = FairEngine::new(FairParams::default());
    let mut m = Market::default();
    let to_limit = to_s.map(|s| s * NS_PER_S);
    let mut next_grid: Option<u64> = None;
    let mut first_ns = None;
    let mut last_ns = 0;
    let mut events = Vec::new();
    let mut book_lags: Vec<i64> = Vec::new();
    let mut trades_raw: Vec<(Print, Option<u64>)> = Vec::new();

    let push_grid = |m: &mut Market, engine: &mut FairEngine, t: u64| {
        let fv = engine.fair(t);
        m.fair.push(fv.map_or(f64::NAN, |f| f.fair));
        m.conf_bps.push(fv.map_or(f64::NAN, |f| f.conf_bps));
        m.usdc.push(engine.usdc().unwrap_or(f64::NAN));
    };

    for rec in replay.by_ref() {
        // Keep 60 s past the end for markouts.
        if to_limit.is_some_and(|to| rec.recv_ns > to + 70 * NS_PER_S) {
            break;
        }
        first_ns.get_or_insert(rec.recv_ns);
        let g = *next_grid.get_or_insert_with(|| {
            let t0 = rec.recv_ns.div_ceil(GRID_NS) * GRID_NS;
            m.grid_t0 = t0;
            t0
        });
        let mut g = g;
        while g < rec.recv_ns {
            push_grid(&mut m, &mut engine, g);
            g += GRID_NS;
        }
        next_grid = Some(g);
        last_ns = rec.recv_ns;

        let parser = match parsers.entry(rec.feed) {
            Entry::Occupied(e) => e.into_mut(),
            Entry::Vacant(v) => match Parser::for_feed(rec.feed) {
                Some(p) => v.insert(p),
                None => continue,
            },
        };
        events.clear();
        if parser.parse(rec.recv_ns, &rec.msg, &mut events).is_err() {
            m.parse_errors += 1;
            continue;
        }
        for ev in &events {
            engine.update(ev);
            match ev {
                Event::Bbo(b) if b.feed == Feed::BinancePerp => {
                    m.perp_book.push((b.recv_ns, b.bid, b.ask));
                    if let Some(ms) = b.exch_ts_ms {
                        book_lags.push(b.recv_ns.cast_signed() - (ms * NS_PER_MS).cast_signed());
                    }
                }
                Event::Trade(t) if t.feed == Feed::BinancePerp => trades_raw.push((
                    Print {
                        t: t.recv_ns,
                        size_sol: t.size,
                        taker_buy: t.taker_side == TakerSide::Buy,
                    },
                    t.exch_ts_ms,
                )),
                Event::Mark(k) => m.marks.push(MarkPt {
                    t: k.recv_ns,
                    mark: k.mark,
                    rate: k.funding_rate,
                    next_funding_ms: k.next_funding_ms,
                }),
                _ => {}
            }
        }
    }
    if let Some(g) = next_grid
        && g <= last_ns
    {
        push_grid(&mut m, &mut engine, g);
    }
    m.skipped_lines = replay.skipped_lines();
    // aggTrades arrive later than the book (the stream batches them), so a print timed at receipt
    // would meet a book that already moved. Time each print at its exchange trade time plus the
    // book feed's own median transport lag, then re-sort.
    m.book_lag_ns = median(&mut book_lags);
    let mut trade_lags: Vec<i64> = trades_raw
        .iter()
        .filter_map(|(p, ms)| ms.map(|ms| p.t.cast_signed() - (ms * NS_PER_MS).cast_signed()))
        .collect();
    m.trade_lag_ns = median(&mut trade_lags);
    m.prints = trades_raw
        .into_iter()
        .map(|(mut p, ms)| {
            if let (Some(ms), Some(lag)) = (ms, m.book_lag_ns) {
                p.t = ((ms * NS_PER_MS).cast_signed() + lag)
                    .max(0)
                    .cast_unsigned();
            }
            p
        })
        .collect();
    m.prints.sort_by_key(|p| p.t);
    let first = first_ns.ok_or_else(|| anyhow::anyhow!("no records in {}", data.display()))?;
    m.start_ns = (first + warmup_s * NS_PER_S).max(from_s.map_or(0, |s| s * NS_PER_S));
    m.end_ns = to_limit.map_or(last_ns, |to| to.min(last_ns));
    anyhow::ensure!(
        m.end_ns > m.start_ns,
        "empty window: start {} end {}",
        m.start_ns,
        m.end_ns
    );
    Ok(m)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Flow {
    Organic,
    Arb,
}

/// One pool fill, from the maker's side.
#[derive(Debug, Clone, Copy)]
struct PoolFill {
    t: u64,
    flow: Flow,
    /// Base the pool received (negative when it sold base).
    dbase: f64,
    fair: f64,
}

/// Per-slot output row.
#[derive(Debug, Clone, Copy, Serialize)]
pub struct Row {
    pub t_ns: u64,
    pub fair: f64,
    pub onchain_mid: f64,
    pub inventory_sol: f64,
    pub perp_pos_sol: f64,
    pub net_delta_usd: f64,
    pub equity: f64,
    pub pnl: f64,
    pub edge_organic: f64,
    pub edge_arb: f64,
    pub pool_mtm: f64,
    pub hedge_mtm: f64,
    pub funding: f64,
    pub hedge_fees: f64,
    pub gas: f64,
}

#[derive(Debug, Clone, Copy, Default, Serialize)]
pub struct FlowStats {
    pub fills: u64,
    pub base_sol: f64,
    pub volume_usd: f64,
    /// Fill vs fair at fill time.
    pub edge_usd: f64,
    /// `dbase * (fair(t + h) - fair(t))`, per horizon in `MARKOUT_S`.
    pub markout_usd: [f64; 3],
    /// Fills whose markout horizon ran past the data.
    pub markout_missing: [u64; 3],
}

#[derive(Debug, Clone, Copy, Default, Serialize)]
pub struct Counters {
    pub slots: u64,
    pub updates: u64,
    pub force_price: u64,
    pub hold_quiet: u64,
    pub hold_halted_engine: u64,
    pub hold_halted_conf: u64,
    pub hold_not_tradable: u64,
    pub hold_other: u64,
    pub clamped: u64,
    pub stale_slots: u64,
    pub hard_limit_slots: u64,
    pub killed_at_slot: Option<u64>,
    pub organic_skipped_untradable: u64,
    pub organic_skipped_depth: u64,
    pub hedges: u64,
    pub hedge_skipped_no_book: u64,
    pub funding_events: u64,
    pub arb_passes_skipped_halted: u64,
    pub arb_passes_after_update: u64,
}

#[derive(Debug, Clone, Serialize)]
pub struct Summary {
    pub params: Params,
    pub start_ns: u64,
    pub end_ns: u64,
    pub counters: Counters,
    pub organic: FlowStats,
    pub arb: FlowStats,
    pub initial_equity: f64,
    pub final_equity: f64,
    pub pnl: f64,
    pub edge_organic: f64,
    pub edge_arb: f64,
    pub pool_mtm: f64,
    pub hedge_mtm: f64,
    pub funding: f64,
    pub hedge_fees: f64,
    pub gas: f64,
    pub hedge_volume_usd: f64,
    pub identity_error: f64,
    pub max_abs_inventory_dev_sol: f64,
    /// Net delta after the slot-end hedge.
    pub max_abs_net_delta_usd: f64,
    /// Net delta after every fill, before any hedge.
    pub max_abs_pre_hedge_delta_usd: f64,
    pub largest_hedge_usd: f64,
    pub initial_hedge_fee: f64,
    pub book_lag_ms: f64,
    pub trade_lag_ms: f64,
    pub max_drawdown_usd: f64,
    pub minutes: usize,
    pub sharpe_annualized: f64,
    pub pnl_per_1m_organic: f64,
    pub parse_errors: u64,
    pub skipped_lines: u64,
}

pub struct Outcome {
    pub summary: Summary,
    pub rows: Vec<Row>,
}

/// Mutable simulation state.
struct Sim<'a> {
    m: &'a Market,
    p: Params,
    ladder: Ladder,
    base: u64,
    quote: u64,
    init_base_ui: f64,
    last_update_slot: u64,
    consumed_ask: u64,
    consumed_bid: u64,
    /// Fair value the pool is currently marked at.
    cur_fair: f64,
    pool_mtm: f64,
    perp_pos: f64,
    perp_cash_usdt: f64,
    hedge_fees: f64,
    hedge_volume_usd: f64,
    funding: f64,
    gas: f64,
    fills: Vec<PoolFill>,
    organic: FlowStats,
    arb: FlowStats,
    c: Counters,
    killed: bool,
    /// `(t, base, quote, net delta SOL)` after every fill and hedge, in time order.
    hist: Vec<(u64, u64, u64, f64)>,
    max_pre_delta_usd: f64,
    largest_hedge_usd: f64,
    initial_hedge_fee: f64,
}

/// Exact quote atoms `walk_buy` charges for `base` atoms from `consumed`: the sum of each level's
/// rounded-up cost. `None` when the ladder lacks the depth.
fn buy_cost(ladder: &Ladder, mut consumed: u64, mut base: u64) -> Option<u64> {
    let size = ladder.level_size_base_atoms;
    let mut cost: u64 = 0;
    while base > 0 {
        let level = u8::try_from(consumed / size)
            .ok()
            .filter(|l| *l < ladder.num_levels)?;
        let avail = size - consumed % size;
        let take = base.min(avail);
        let price = ladder.ask_price(level).ok()?;
        let c = mul_div_ceil(u128::from(take), u128::from(price), PRICE_SCALE)?;
        cost = cost.checked_add(u64::try_from(c).ok()?)?;
        consumed += take;
        base -= take;
    }
    Some(cost)
}

impl<'a> Sim<'a> {
    fn new(m: &'a Market, p: Params, fair0: f64) -> anyhow::Result<Self> {
        let base = ui_to_atoms(p.inventory_sol, DEC.base)
            .ok_or_else(|| anyhow::anyhow!("bad inventory"))?;
        let quote = ui_to_atoms(p.inventory_sol * fair0, DEC.quote)
            .ok_or_else(|| anyhow::anyhow!("bad quote inventory"))?;
        let ladder = Ladder {
            mid_price: 0,
            half_spread_bps: p.half_spread_bps,
            level_step_bps: p.level_step_bps,
            level_size_base_atoms: ui_to_atoms(p.level_size_sol, DEC.base)
                .ok_or_else(|| anyhow::anyhow!("bad level size"))?,
            num_levels: p.num_levels,
        };
        ladder
            .validate_shape()
            .map_err(|e| anyhow::anyhow!("invalid ladder: {e:?}"))?;
        Ok(Self {
            m,
            p,
            ladder,
            base,
            quote,
            init_base_ui: base as f64 / BASE_UNIT,
            last_update_slot: 0,
            consumed_ask: 0,
            consumed_bid: 0,
            cur_fair: fair0,
            pool_mtm: 0.0,
            perp_pos: 0.0,
            perp_cash_usdt: 0.0,
            hedge_fees: 0.0,
            hedge_volume_usd: 0.0,
            funding: 0.0,
            gas: 0.0,
            fills: Vec::new(),
            organic: FlowStats::default(),
            arb: FlowStats::default(),
            c: Counters::default(),
            killed: false,
            hist: Vec::new(),
            max_pre_delta_usd: 0.0,
            largest_hedge_usd: 0.0,
            initial_hedge_fee: 0.0,
        })
        .map(|mut s: Self| {
            s.snapshot(0);
            s
        })
    }

    fn base_ui(&self) -> f64 {
        self.base as f64 / BASE_UNIT
    }

    fn quote_ui(&self) -> f64 {
        self.quote as f64 / QUOTE_UNIT
    }

    fn pool_value(&self) -> f64 {
        self.quote_ui() + self.base_ui() * self.cur_fair
    }

    /// Re-mark the pool inventory at the fair value as of `t`.
    fn revalue(&mut self, t: u64) {
        if let Some(f) = self.m.value_fair(t) {
            self.pool_mtm += self.base_ui() * (f - self.cur_fair);
            self.cur_fair = f;
        }
    }

    fn perp_value(&self, t: u64) -> f64 {
        if self.perp_pos == 0.0 && self.perp_cash_usdt == 0.0 {
            return 0.0;
        }
        let (Some((_, bid, ask)), Some(usdc)) = (self.m.perp_book_at(t), self.m.usdc_at(t)) else {
            return 0.0;
        };
        (self.perp_cash_usdt + self.perp_pos * f64::midpoint(bid, ask)) / usdc
    }

    /// Pool base plus perp position: the strategy is hedged from the start.
    fn net_delta_sol(&self) -> f64 {
        self.base_ui() + self.perp_pos
    }

    fn snapshot(&mut self, t: u64) {
        let d = self.net_delta_sol();
        self.hist.push((t, self.base, self.quote, d));
    }

    /// Vault balances and net delta as known at `t`.
    fn state_at(&self, t: u64) -> (u64, u64, f64) {
        let i = self.hist.partition_point(|h| h.0 <= t);
        match i.checked_sub(1) {
            Some(j) => (self.hist[j].1, self.hist[j].2, self.hist[j].3),
            None => (self.base, self.quote, self.net_delta_sol()),
        }
    }

    fn tradable(&self, slot: u64, paused: bool) -> bool {
        !paused
            && !self.killed
            && self.ladder.mid_price > 0
            && is_fresh(slot, self.last_update_slot, self.p.max_age_slots)
    }

    fn record_fill(&mut self, t: u64, flow: Flow, dbase_atoms: i128, dquote_atoms: i128) {
        let dbase = dbase_atoms as f64 / BASE_UNIT;
        let dquote = dquote_atoms as f64 / QUOTE_UNIT;
        let edge = dquote + dbase * self.cur_fair;
        let s = match flow {
            Flow::Organic => &mut self.organic,
            Flow::Arb => &mut self.arb,
        };
        s.fills += 1;
        s.base_sol += dbase.abs();
        s.volume_usd += dquote.abs();
        s.edge_usd += edge;
        self.fills.push(PoolFill {
            t,
            flow,
            dbase,
            fair: self.cur_fair,
        });
        self.snapshot(t);
        self.max_pre_delta_usd = self
            .max_pre_delta_usd
            .max((self.net_delta_sol() * self.cur_fair).abs());
    }

    /// Trader buys `want` base atoms (pool sells base). Returns the base actually filled.
    fn trader_buy(&mut self, t: u64, flow: Flow, want: u64) -> Option<u64> {
        let depth = self.ladder.depth_base_atoms().ok()?;
        let want = want
            .min(depth.saturating_sub(self.consumed_ask))
            // Rounding of a partial level can hand out a few atoms more than asked.
            .min(self.base.saturating_sub(16));
        if want == 0 {
            return None;
        }
        let mut cost = buy_cost(&self.ladder, self.consumed_ask, want)?;
        let mut fill: Option<Fill> = None;
        for _ in 0..4 {
            match self
                .ladder
                .quote_exact_in(Side::BuyBase, self.consumed_ask, cost)
            {
                Ok(f) => {
                    fill = Some(f);
                    break;
                }
                Err(PricingError::InsufficientDepth) if cost > 1 => cost -= 1,
                Err(_) => return None,
            }
        }
        let f = fill?;
        if f.amount_out > self.base {
            return None;
        }
        self.revalue(t);
        self.base -= f.amount_out;
        self.quote += cost;
        self.consumed_ask = f.consumed_after;
        self.record_fill(t, flow, -i128::from(f.amount_out), i128::from(cost));
        Some(f.amount_out)
    }

    /// Trader sells `want` base atoms (pool buys base). Returns the base actually filled.
    fn trader_sell(&mut self, t: u64, flow: Flow, want: u64) -> Option<u64> {
        let depth = self.ladder.depth_base_atoms().ok()?;
        let mut want = want.min(depth.saturating_sub(self.consumed_bid));
        for _ in 0..4 {
            if want == 0 {
                return None;
            }
            let f = self
                .ladder
                .quote_exact_in(Side::SellBase, self.consumed_bid, want)
                .ok()?;
            if f.amount_out <= self.quote {
                self.revalue(t);
                self.quote -= f.amount_out;
                self.base += want;
                self.consumed_bid = f.consumed_after;
                self.record_fill(t, flow, i128::from(want), -i128::from(f.amount_out));
                return Some(want);
            }
            // Not enough quote in the vault: shrink to what it can pay.
            want = (u128::from(want) * u128::from(self.quote) / u128::from(f.amount_out) * 99 / 100)
                as u64;
        }
        None
    }

    /// Base atoms on `side` whose level price beats `fair` by more than the arbitrage cost.
    fn arb_size(&self, side: Side, fair: f64) -> u64 {
        let Ok(depth) = self.ladder.depth_base_atoms() else {
            return 0;
        };
        let lvl = self.ladder.level_size_base_atoms;
        let c = self.p.arb_cost_bps / BPS;
        let mut consumed = match side {
            Side::BuyBase => self.consumed_ask,
            Side::SellBase => self.consumed_bid,
        };
        let mut take = 0;
        while consumed < depth {
            let level = (consumed / lvl) as u8;
            let ok = match side {
                Side::BuyBase => self
                    .ladder
                    .ask_price(level)
                    .is_ok_and(|p| price_to_usd(p, DEC) < fair * (1.0 - c)),
                Side::SellBase => self
                    .ladder
                    .bid_price(level)
                    .is_ok_and(|p| price_to_usd(p, DEC) > fair * (1.0 + c)),
            };
            if !ok {
                break;
            }
            let avail = lvl - consumed % lvl;
            take += avail;
            consumed += avail;
        }
        take
    }

    fn arbitrage(&mut self, t: u64) {
        let Some(fair) = self.m.fair_at(t) else {
            self.c.arb_passes_skipped_halted += 1;
            return;
        };
        let to_buy = self.arb_size(Side::BuyBase, fair);
        if to_buy > 0 {
            self.trader_buy(t, Flow::Arb, to_buy);
        }
        let to_sell = self.arb_size(Side::SellBase, fair);
        if to_sell > 0 {
            self.trader_sell(t, Flow::Arb, to_sell);
        }
    }

    /// Trades the perp to flatten the net delta when it exceeds the threshold (always when
    /// `force`). Counted from `t`; filled at the book `hedge_latency` later.
    fn hedge(&mut self, t: u64, force: bool) -> f64 {
        let delta = self.net_delta_sol();
        if !force && (delta * self.cur_fair).abs() <= self.p.hedge_threshold_usd {
            return 0.0;
        }
        let exec_t = t + self.p.hedge_latency_ms * NS_PER_MS;
        let book = self
            .m
            .perp_book_at(exec_t)
            .filter(|b| exec_t - b.0 <= HEDGE_BOOK_MAX_AGE_NS);
        let (Some((_, bid, ask)), Some(usdc)) = (book, self.m.usdc_at(exec_t)) else {
            self.c.hedge_skipped_no_book += 1;
            return 0.0;
        };
        let qty = -delta;
        let px = if qty > 0.0 { ask } else { bid };
        let notional = qty.abs() * px;
        self.perp_cash_usdt -= qty * px;
        self.perp_pos += qty;
        let fee = notional * self.p.hedge_fee_bps / BPS / usdc;
        self.hedge_fees += fee;
        self.hedge_volume_usd += notional / usdc;
        self.largest_hedge_usd = self.largest_hedge_usd.max(notional / usdc);
        self.c.hedges += 1;
        self.snapshot(t);
        fee
    }

    /// Applies Binance funding for every funding time in `(t0, t1]`.
    fn funding(&mut self, t0: u64, t1: u64) {
        let p_ns = FUNDING_PERIOD_MS * NS_PER_MS;
        let mut ft = (t0 / p_ns + 1) * p_ns;
        while ft <= t1 {
            let ft_ms = ft / NS_PER_MS;
            if self.perp_pos != 0.0
                && let (Some(k), Some(usdc)) = (
                    self.m.mark_at(ft).filter(|k| k.next_funding_ms == ft_ms),
                    self.m.usdc_at(ft),
                )
            {
                // A long pays a positive rate.
                self.funding -= self.perp_pos * k.mark * k.rate / usdc;
                self.c.funding_events += 1;
            }
            ft += p_ns;
        }
    }

    fn equity(&self, t: u64) -> f64 {
        self.pool_value() + self.perp_value(t) + self.funding - self.hedge_fees - self.gas
    }

    fn update_cost_usd(&self) -> f64 {
        self.p.update_cost_lamports as f64 / LAMPORTS_PER_SOL * self.cur_fair
    }

    fn land_update(&mut self, slot: u64, mid: u64) {
        self.ladder.mid_price = mid;
        self.last_update_slot = slot;
        self.consumed_ask = 0;
        self.consumed_bid = 0;
        self.gas += self.update_cost_usd();
    }
}

/// Pass 2: run the strategy over `m`.
#[allow(clippy::too_many_lines)]
pub fn simulate(m: &Market, p: Params) -> anyhow::Result<Outcome> {
    anyhow::ensure!(p.slot_ms > 0, "slot_ms must be positive");
    anyhow::ensure!(
        p.heartbeat_slots < p.max_age_slots,
        "heartbeat_slots must be below max_age_slots"
    );
    let slot_ns = p.slot_ms * NS_PER_MS;
    let fair0 = m
        .value_fair(m.start_ns)
        .ok_or_else(|| anyhow::anyhow!("no fair value at the start of the window"))?;
    let mut s = Sim::new(m, p, fair0)?;
    let initial_equity = s.pool_value();
    // Delta-neutral from the start: short the starting base on the perp, before any quote.
    s.initial_hedge_fee = s.hedge(m.start_ns, true);
    if let Some(h) = s.hist.last_mut() {
        h.0 = 0;
    }
    let mut publisher = Publisher::new(PolicyParams {
        threshold_bps: p.threshold_bps,
        heartbeat_slots: p.heartbeat_slots,
        clamp_warn_slots: 20,
        max_state_age_ms: u64::MAX,
    });
    let latency_ns = p.publish_latency_ms * NS_PER_MS;
    let mut prints = m.prints.partition_point(|x| x.t < m.start_ns);
    let mut rows = Vec::new();
    let mut slot: u64 = 1; // slot 0 means "never updated"
    let mut t0 = m.start_ns;

    while t0 + slot_ns <= m.end_ns {
        let t1 = t0 + slot_ns;
        s.c.slots += 1;
        s.revalue(t0);

        // Price update computed `publish_latency` before the slot, landing at its start. The bot
        // only knows the vaults and net delta as of that moment.
        let decided_at = t0.saturating_sub(latency_ns);
        let (base_k, quote_k, delta_k) = s.state_at(decided_at);
        let fair = m.fair_at(decided_at);

        // Circuit breaker (c): pause while the known net delta (fills since the last hedge
        // included) is beyond the hard limit; it clears once a hedge brings it back.
        let paused_hard = fair
            .or(m.value_fair(decided_at))
            .is_some_and(|f| (delta_k * f).abs() > p.hard_limit_usd);
        if paused_hard {
            s.c.hard_limit_slots += 1;
        }
        let paused = paused_hard || s.killed;

        let conf_ok = m.conf_at(decided_at).is_some_and(|c| c <= p.max_conf_bps);
        let target = fair.filter(|_| conf_ok).and_then(|f| {
            let share = base_value_share(base_k as f64 / BASE_UNIT, quote_k as f64 / QUOTE_UNIT, f);
            usd_to_price(skewed_fair(f, skew_bps(share, p.skew_max_bps)), DEC)
        });
        if s.ladder.mid_price == 0 {
            // First price: the admin's `force_price`.
            if let (Some(mid), false) = (target, paused) {
                s.land_update(slot, mid);
                publisher.record_sent(slot);
                s.c.force_price += 1;
            }
        } else {
            let ev = publisher.evaluate(&Inputs {
                slot,
                target,
                onchain_mid: s.ladder.mid_price,
                last_update_slot: s.last_update_slot,
                state_age_ms: 0,
                max_move_bps: p.max_move_bps,
                paused,
                pending: false,
            });
            match ev.decision {
                Decision::Send { mid, clamped } => {
                    s.land_update(slot, mid);
                    publisher.record_sent(slot);
                    s.c.updates += 1;
                    if clamped {
                        s.c.clamped += 1;
                    }
                }
                Decision::Hold(Hold::Quiet) => s.c.hold_quiet += 1,
                Decision::Hold(Hold::Halted) => {
                    if fair.is_none() {
                        s.c.hold_halted_engine += 1;
                    } else {
                        s.c.hold_halted_conf += 1;
                    }
                }
                Decision::Hold(Hold::NotTradable) => s.c.hold_not_tradable += 1,
                Decision::Hold(_) => s.c.hold_other += 1,
            }
        }
        let tradable = s.tradable(slot, paused);
        if !tradable && s.ladder.mid_price > 0 && !paused {
            s.c.stale_slots += 1;
        }
        // A fresh price can be picked off the moment it lands.
        if tradable && s.last_update_slot == slot {
            s.c.arb_passes_after_update += 1;
            s.arbitrage(t0);
        }

        // Organic flow during the slot.
        while prints < m.prints.len() && m.prints[prints].t < t1 {
            let pr = m.prints[prints];
            prints += 1;
            if !tradable {
                s.c.organic_skipped_untradable += 1;
                continue;
            }
            let Some(want) = ui_to_atoms(pr.size_sol * p.flow_share, DEC.base) else {
                continue;
            };
            if want == 0 {
                continue;
            }
            let got = if pr.taker_buy {
                s.trader_buy(pr.t, Flow::Organic, want)
            } else {
                s.trader_sell(pr.t, Flow::Organic, want)
            };
            if got.is_none() {
                s.c.organic_skipped_depth += 1;
            }
        }

        // Arbitrage at the end of the slot, then hedge and funding.
        if tradable {
            s.arbitrage(t1);
        }
        s.revalue(t1);
        s.hedge(t1, false);
        s.funding(t0, t1);

        let equity = s.equity(t1);
        let pnl = equity - initial_equity;
        // Circuit breaker (d): session loss limit.
        if !s.killed && pnl < -p.kill_usd {
            s.killed = true;
            s.c.killed_at_slot = Some(slot);
        }
        let hedge_mtm = s.perp_value(t1);
        rows.push(Row {
            t_ns: t1,
            fair: s.cur_fair,
            onchain_mid: if s.ladder.mid_price > 0 {
                price_to_usd(s.ladder.mid_price, DEC)
            } else {
                f64::NAN
            },
            inventory_sol: s.base_ui(),
            perp_pos_sol: s.perp_pos,
            net_delta_usd: s.net_delta_sol() * s.cur_fair,
            equity,
            pnl,
            edge_organic: s.organic.edge_usd,
            edge_arb: s.arb.edge_usd,
            pool_mtm: s.pool_mtm,
            hedge_mtm,
            funding: s.funding,
            hedge_fees: s.hedge_fees,
            gas: s.gas,
        });
        t0 = t1;
        slot += 1;
    }
    anyhow::ensure!(!rows.is_empty(), "window shorter than one slot");

    // Markouts from the fills.
    for f in &s.fills {
        let st = match f.flow {
            Flow::Organic => &mut s.organic,
            Flow::Arb => &mut s.arb,
        };
        for (j, h) in MARKOUT_S.iter().enumerate() {
            match m.value_fair(f.t + h * NS_PER_S) {
                Some(later) if f.t + h * NS_PER_S <= m.fair_end() => {
                    st.markout_usd[j] += f.dbase * (later - f.fair);
                }
                _ => st.markout_missing[j] += 1,
            }
        }
    }

    let last = *rows.last().ok_or_else(|| anyhow::anyhow!("no rows"))?;
    let components =
        last.edge_organic + last.edge_arb + last.pool_mtm + last.hedge_mtm + last.funding
            - last.hedge_fees
            - last.gas;
    let identity_error = last.pnl - components;
    anyhow::ensure!(
        identity_error.abs() <= IDENTITY_TOL,
        "PnL components do not add up: pnl {} vs components {components}",
        last.pnl
    );

    let summary = summarize(m, p, &s, &rows, initial_equity, identity_error);
    Ok(Outcome { summary, rows })
}

impl Market {
    /// Time of the last grid point.
    fn fair_end(&self) -> u64 {
        self.grid_t0 + (self.fair.len().saturating_sub(1) as u64) * GRID_NS
    }
}

fn summarize(
    m: &Market,
    p: Params,
    s: &Sim<'_>,
    rows: &[Row],
    initial_equity: f64,
    identity_error: f64,
) -> Summary {
    let last = rows[rows.len() - 1];
    let mut peak = f64::NEG_INFINITY;
    let mut max_dd: f64 = 0.0;
    let (mut max_inv, mut max_delta): (f64, f64) = (0.0, 0.0);
    for r in rows {
        peak = peak.max(r.equity);
        max_dd = max_dd.max(peak - r.equity);
        max_inv = max_inv.max((r.inventory_sol - s.init_base_ui).abs());
        max_delta = max_delta.max(r.net_delta_usd.abs());
    }
    // One equity sample per whole minute since the start.
    let mut minute_eq = vec![initial_equity];
    let mut next = m.start_ns + 60 * NS_PER_S;
    for r in rows {
        if r.t_ns >= next {
            minute_eq.push(r.equity);
            next += 60 * NS_PER_S;
        }
    }
    let rets: Vec<f64> = minute_eq
        .windows(2)
        .map(|w| (w[1] - w[0]) / initial_equity)
        .collect();
    let sharpe = if rets.len() >= 2 {
        let n = rets.len() as f64;
        let mean = rets.iter().sum::<f64>() / n;
        let var = rets.iter().map(|r| (r - mean).powi(2)).sum::<f64>() / (n - 1.0);
        if var > 0.0 {
            mean / var.sqrt() * (525_600_f64).sqrt()
        } else {
            f64::NAN
        }
    } else {
        f64::NAN
    };
    Summary {
        params: p,
        start_ns: m.start_ns,
        end_ns: last.t_ns,
        counters: s.c,
        organic: s.organic,
        arb: s.arb,
        initial_equity,
        final_equity: last.equity,
        pnl: last.pnl,
        edge_organic: last.edge_organic,
        edge_arb: last.edge_arb,
        pool_mtm: last.pool_mtm,
        hedge_mtm: last.hedge_mtm,
        funding: last.funding,
        hedge_fees: last.hedge_fees,
        gas: last.gas,
        hedge_volume_usd: s.hedge_volume_usd,
        identity_error,
        max_abs_inventory_dev_sol: max_inv,
        max_abs_net_delta_usd: max_delta,
        max_abs_pre_hedge_delta_usd: s.max_pre_delta_usd,
        largest_hedge_usd: s.largest_hedge_usd,
        initial_hedge_fee: s.initial_hedge_fee,
        book_lag_ms: m.book_lag_ns.map_or(f64::NAN, |l| l as f64 / 1e6),
        trade_lag_ms: m.trade_lag_ns.map_or(f64::NAN, |l| l as f64 / 1e6),
        max_drawdown_usd: max_dd,
        minutes: rets.len(),
        sharpe_annualized: sharpe,
        pnl_per_1m_organic: if s.organic.volume_usd > 0.0 {
            last.pnl / s.organic.volume_usd * 1e6
        } else {
            f64::NAN
        },
        parse_errors: m.parse_errors,
        skipped_lines: m.skipped_lines,
    }
}

fn iso(ns: u64) -> String {
    let secs = ns / NS_PER_S;
    let days = secs / 86_400;
    let rem = secs % 86_400;
    // Civil date from days since 1970-01-01 (Howard Hinnant's algorithm).
    let z = days.cast_signed() + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z - era * 146_097;
    let yoe = (doe - doe / 1_460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let mo = if mp < 10 { mp + 3 } else { mp - 9 };
    let y = yoe + era * 400 + i64::from(mo <= 2);
    format!(
        "{y:04}-{mo:02}-{d:02} {:02}:{:02}:{:02}",
        rem / 3_600,
        rem % 3_600 / 60,
        rem % 60
    )
}

fn f2(x: f64) -> String {
    if x.is_finite() {
        format!("{x:.2}")
    } else {
        "-".to_owned()
    }
}

fn bps_of(x: f64, vol: f64) -> String {
    if vol > 0.0 {
        f2(x / vol * BPS)
    } else {
        "-".to_owned()
    }
}

/// Markdown report.
#[allow(clippy::too_many_lines)]
pub fn render(sm: &Summary, data: &str) -> String {
    let p = &sm.params;
    let c = &sm.counters;
    let mut o = String::new();
    let _ = writeln!(o, "# PropAMM market-making backtest\n");
    let _ = writeln!(
        o,
        "- Data: `{data}`, {} to {} UTC ({:.1} min, {} slots of {} ms).",
        iso(sm.start_ns),
        iso(sm.end_ns),
        (sm.end_ns - sm.start_ns) as f64 / 60e9,
        c.slots,
        p.slot_ms
    );
    let _ = writeln!(
        o,
        "- Ladder: ±{} bps + {} bps/level, {} levels × {} SOL per side; skew max {} bps; update threshold {} bps, heartbeat {} slots, max age {} slots, publish latency {} ms.",
        p.half_spread_bps,
        p.level_step_bps,
        p.num_levels,
        p.level_size_sol,
        p.skew_max_bps,
        p.threshold_bps,
        p.heartbeat_slots,
        p.max_age_slots,
        p.publish_latency_ms
    );
    let _ = writeln!(
        o,
        "- Flows: organic = {:.2}% of every Binance SOLUSDT perp aggTrade, timed at the trade time plus the perp book feed's median lag ({} ms; aggTrade receipt lags by {} ms). Arbitrage right after each update lands and at each slot end, against the zero-latency fair, cost {} bps.",
        p.flow_share * 100.0,
        f2(sm.book_lag_ms),
        f2(sm.trade_lag_ms),
        p.arb_cost_bps,
    );
    let _ = writeln!(
        o,
        "- Hedge: delta-neutral from the start (perp short of the starting base, fee ${}), then Binance perp at the book {} ms after the slot end, {} bps taker, when |pool base + perp| > ${}.",
        f2(sm.initial_hedge_fee),
        p.hedge_latency_ms,
        p.hedge_fee_bps,
        p.hedge_threshold_usd
    );
    let _ = writeln!(
        o,
        "- Model limits: organic flow is price-insensitive (a fixed share of Binance taker flow whatever our price), so wider spreads lose no flow here. Hedges fill in full at the top of the book with no depth cap. Updates always land exactly `publish_latency` after the decision. The arbitrageur is skipped while the fair engine is halted ({} passes). The identity check constrains the pool side only; the perp leg is marked at its own mid.",
        c.arb_passes_skipped_halted
    );
    let _ = writeln!(
        o,
        "- Costs: {} lamports per price update at the SOL fair value. Funding: applied at Binance funding times inside the window ({} events).",
        p.update_cost_lamports, c.funding_events
    );
    let _ = writeln!(
        o,
        "- Inputs: {} parse errors, {} malformed lines skipped.\n",
        sm.parse_errors, sm.skipped_lines
    );

    let _ = writeln!(o, "## PnL (USDC)\n");
    let _ = writeln!(o, "| component | USD |");
    let _ = writeln!(o, "|---|---:|");
    for (k, v) in [
        ("spread capture, organic", sm.edge_organic),
        ("spread capture, arbitrage", sm.edge_arb),
        ("pool inventory mark-to-market", sm.pool_mtm),
        ("hedge (perp) mark-to-market", sm.hedge_mtm),
        ("funding", sm.funding),
        ("hedge fees", -sm.hedge_fees),
        ("price-update gas", -sm.gas),
    ] {
        let _ = writeln!(o, "| {k} | {} |", f2(v));
    }
    let _ = writeln!(o, "| **total** | **{}** |", f2(sm.pnl));
    let _ = writeln!(
        o,
        "\nCapital ${} (pool at start). Identity error {:.2e} USD. Max drawdown ${}. Max |inventory − start| {} SOL. Max |net delta| ${} before hedging (after any fill), ${} after the slot-end hedge; largest hedge ${}. Sharpe {} (annualized from {} one-minute returns; a short window, read as indicative only).\n",
        f2(sm.initial_equity),
        sm.identity_error,
        f2(sm.max_drawdown_usd),
        f2(sm.max_abs_inventory_dev_sol),
        f2(sm.max_abs_pre_hedge_delta_usd),
        f2(sm.max_abs_net_delta_usd),
        f2(sm.largest_hedge_usd),
        f2(sm.sharpe_annualized),
        sm.minutes
    );

    let _ = writeln!(o, "## Flows\n");
    let _ = writeln!(
        o,
        "| flow | fills | SOL | volume $ | edge $ | edge bps | markout 1s $ | 10s $ | 60s $ | net@60s bps |"
    );
    let _ = writeln!(o, "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|");
    for (name, f) in [("organic", &sm.organic), ("arbitrage", &sm.arb)] {
        let _ = writeln!(
            o,
            "| {name} | {} | {} | {} | {} | {} | {} | {} | {} | {} |",
            f.fills,
            f2(f.base_sol),
            f2(f.volume_usd),
            f2(f.edge_usd),
            bps_of(f.edge_usd, f.volume_usd),
            f2(f.markout_usd[0]),
            f2(f.markout_usd[1]),
            f2(f.markout_usd[2]),
            bps_of(f.edge_usd + f.markout_usd[2], f.volume_usd)
        );
    }
    let _ = writeln!(
        o,
        "\nMarkout = pool base change × (fair(t+h) − fair(t)); negative is adverse selection. PnL per $1M organic volume: ${}. Hedges: {} trades, ${} notional.\n",
        f2(sm.pnl_per_1m_organic),
        c.hedges,
        f2(sm.hedge_volume_usd)
    );

    let _ = writeln!(o, "## Updates and risk controls\n");
    let _ = writeln!(o, "| event | count |");
    let _ = writeln!(o, "|---|---:|");
    for (k, v) in [
        ("price updates sent", c.updates),
        ("force_price (first price)", c.force_price),
        ("held: within threshold", c.hold_quiet),
        ("held: fair engine halted", c.hold_halted_engine),
        ("held: source dispersion > max conf", c.hold_halted_conf),
        ("held: paused (hard limit or kill)", c.hold_not_tradable),
        ("updates clamped to the move band", c.clamped),
        ("slots with a stale (rejected) price", c.stale_slots),
        ("slots paused at the delta hard limit", c.hard_limit_slots),
        (
            "organic prints while not tradable",
            c.organic_skipped_untradable,
        ),
        (
            "organic prints without depth or vault",
            c.organic_skipped_depth,
        ),
        (
            "hedges skipped: no fresh perp book",
            c.hedge_skipped_no_book,
        ),
        (
            "arbitrage passes right after an update",
            c.arb_passes_after_update,
        ),
        (
            "arbitrage passes skipped: fair engine halted",
            c.arb_passes_skipped_halted,
        ),
    ] {
        let _ = writeln!(o, "| {k} | {v} |");
    }
    let _ = writeln!(
        o,
        "| kill switch (loss > ${}) | {} |",
        p.kill_usd,
        c.killed_at_slot
            .map_or_else(|| "not hit".to_owned(), |s| format!("slot {s}"))
    );
    o
}

/// Replay `opts.data`, simulate, write the optional CSV / JSON, return the Markdown report.
pub fn run(opts: &BacktestOptions) -> anyhow::Result<String> {
    let m = load_market(&opts.data, opts.from_s, opts.to_s, opts.warmup_s)?;
    let out = simulate(&m, opts.params)?;
    if let Some(path) = &opts.csv {
        let mut w = std::io::BufWriter::new(std::fs::File::create(path)?);
        writeln!(
            w,
            "t_ns,fair,onchain_mid,inventory_sol,perp_pos_sol,net_delta_usd,equity,pnl,edge_organic,edge_arb,pool_mtm,hedge_mtm,funding,hedge_fees,gas"
        )?;
        for r in &out.rows {
            writeln!(
                w,
                "{},{},{},{},{},{},{},{},{},{},{},{},{},{},{}",
                r.t_ns,
                r.fair,
                r.onchain_mid,
                r.inventory_sol,
                r.perp_pos_sol,
                r.net_delta_usd,
                r.equity,
                r.pnl,
                r.edge_organic,
                r.edge_arb,
                r.pool_mtm,
                r.hedge_mtm,
                r.funding,
                r.hedge_fees,
                r.gas
            )?;
        }
        w.flush()?;
    }
    if let Some(path) = &opts.json {
        std::fs::write(path, serde_json::to_string_pretty(&out.summary)?)?;
    }
    Ok(render(&out.summary, &opts.data.display().to_string()))
}

#[cfg(test)]
mod tests {
    use super::*;

    const S: u64 = NS_PER_S;

    /// Market with a constant fair value, a perp book and USDC at 1, over `secs` seconds.
    fn flat_market(fair: f64, secs: u64) -> Market {
        let n = (secs * S / GRID_NS) as usize + 1;
        Market {
            grid_t0: 0,
            fair: vec![fair; n],
            conf_bps: vec![0.0; n],
            usdc: vec![1.0; n],
            perp_book: vec![(0, fair - 0.01, fair + 0.01)],
            prints: Vec::new(),
            marks: Vec::new(),
            start_ns: 0,
            end_ns: secs * S,
            parse_errors: 0,
            skipped_lines: 0,
            book_lag_ns: None,
            trade_lag_ns: None,
        }
    }

    fn params() -> Params {
        Params {
            skew_max_bps: 0.0,
            ..Params::default()
        }
    }

    fn sim(m: &Market, p: Params) -> Sim<'_> {
        let mut s = Sim::new(m, p, m.fair[0]).unwrap();
        s.land_update(1, usd_to_price(m.fair[0], DEC).unwrap());
        s
    }

    #[test]
    fn buy_cost_matches_the_ladder_walk() {
        let m = flat_market(200.0, 1);
        let s = sim(&m, params());
        let lvl = s.ladder.level_size_base_atoms;
        for want in [1, 1_000_000_007, lvl, lvl + 3, 3 * lvl + 12_345] {
            let cost = buy_cost(&s.ladder, 0, want).unwrap();
            let f = s.ladder.quote_exact_in(Side::BuyBase, 0, cost).unwrap();
            assert!(f.amount_out >= want, "{want}: {}", f.amount_out);
            assert!(f.amount_out <= want + 16, "{want}: {}", f.amount_out);
        }
        // One whole level at $200 * 1.0002: 25 SOL cost 5001 USDC exactly.
        assert_eq!(buy_cost(&s.ladder, 0, lvl), Some(5_001_000_000));
        assert_eq!(buy_cost(&s.ladder, 0, 4 * lvl + 1), None);
    }

    #[test]
    fn organic_buy_fills_at_the_ladder_price() {
        let m = flat_market(200.0, 1);
        let mut s = sim(&m, params());
        let got = s.trader_buy(0, Flow::Organic, 1_000_000_000).unwrap();
        assert!((1_000_000_000..1_000_000_016).contains(&got));
        // Paid 200.04 per SOL: edge 0.04 USD per SOL (2 bps).
        assert!(
            (s.organic.edge_usd - 0.04).abs() < 1e-3,
            "{}",
            s.organic.edge_usd
        );
        assert_eq!(s.quote, 20_000_000_000 + 200_040_000);
    }

    #[test]
    fn arbitrage_takes_only_levels_beyond_its_cost() {
        let m = flat_market(200.0, 1);
        let mut s = sim(&m, params());
        // Fair 200 vs asks 200.04, 200.06, ...: nothing to take.
        assert_eq!(s.arb_size(Side::BuyBase, 200.0), 0);
        assert_eq!(s.arb_size(Side::SellBase, 200.0), 0);
        // Fair jumps to 200.07: with a 1 bp cost the arb needs ask < 200.05 -> level 0 only.
        assert_eq!(
            s.arb_size(Side::BuyBase, 200.07),
            s.ladder.level_size_base_atoms
        );
        // Fair 200.2: threshold 200.18 -> levels 0..=3 (200.04 .. 200.10).
        assert_eq!(
            s.arb_size(Side::BuyBase, 200.2),
            4 * s.ladder.level_size_base_atoms
        );
        // Bids 199.96, 199.94, 199.92, 199.90: fair 199.89, the arb sells while bid > 199.91 -> three levels.
        assert_eq!(
            s.arb_size(Side::SellBase, 199.89),
            3 * s.ladder.level_size_base_atoms
        );
        // After the arb takes a level, the next call starts deeper.
        s.trader_buy(0, Flow::Arb, s.ladder.level_size_base_atoms);
        assert_eq!(s.arb_size(Side::BuyBase, 200.07), 0);
        assert_eq!(s.arb.fills, 1);
    }

    #[test]
    fn arbitrage_loses_money_for_the_pool_on_a_jump() {
        let mut m = flat_market(200.0, 10);
        // Fair jumps 0.5% at 5 s.
        let jump = (5 * S / GRID_NS) as usize;
        for f in &mut m.fair[jump..] {
            *f = 201.0;
        }
        let p = Params {
            hedge_threshold_usd: 1e12,
            ..params()
        };
        let out = simulate(&m, p).unwrap();
        let sm = &out.summary;
        assert!(sm.arb.fills > 0);
        // Edge measured at the fill-time fair is negative for the pool (stale quotes picked off).
        assert!(sm.edge_arb < 0.0, "{}", sm.edge_arb);
        assert!(sm.identity_error.abs() <= IDENTITY_TOL);
        // The move band and threshold logic published new prices after the jump.
        assert!(sm.counters.updates > 0);
    }

    #[test]
    fn accounting_identity_with_flows_hedge_and_funding() {
        let mut m = flat_market(200.0, 120);
        // A random-walk fair and prints in both directions.
        let mut x = 200.0;
        let mut seed: u64 = 7;
        for (i, f) in m.fair.iter_mut().enumerate() {
            seed = seed.wrapping_mul(6_364_136_223_846_793_005).wrapping_add(1);
            let u = (seed >> 33) as f64 / f64::from(1_u32 << 31) - 0.5;
            x *= 1.0 + u * 2e-4;
            *f = x;
            if i % 37 == 0 {
                m.perp_book
                    .push((i as u64 * GRID_NS, x * 1.0003 - 0.01, x * 1.0003 + 0.01));
            }
        }
        for k in 0..2_000_u64 {
            m.prints.push(Print {
                t: k * 60 * NS_PER_MS,
                size_sol: 200.0 + (k % 13) as f64 * 50.0,
                taker_buy: k % 3 != 0,
            });
        }
        let p = Params {
            flow_share: 0.05,
            hedge_threshold_usd: 500.0,
            ..Params::default()
        };
        let out = simulate(&m, p).unwrap();
        let sm = &out.summary;
        assert!(sm.organic.fills > 100);
        assert!(sm.counters.hedges > 0);
        assert!(
            sm.identity_error.abs() <= IDENTITY_TOL,
            "{}",
            sm.identity_error
        );
        // Net delta stays bounded by the hedge threshold plus one slot of flow.
        assert!(sm.max_abs_net_delta_usd < 500.0 + 4.0 * 25.0 * 210.0);
    }

    #[test]
    fn stale_market_gives_no_fills() {
        let mut m = flat_market(200.0, 20);
        // Engine halts after 2 s: no updates, the ladder goes stale after max_age_slots.
        let halt = (2 * S / GRID_NS) as usize;
        for f in &mut m.fair[halt..] {
            *f = f64::NAN;
        }
        for k in 0..200_u64 {
            m.prints.push(Print {
                t: k * 100 * NS_PER_MS,
                size_sol: 100.0,
                taker_buy: k % 2 == 0,
            });
        }
        let p = Params {
            flow_share: 0.1,
            ..params()
        };
        let out = simulate(&m, p).unwrap();
        let sm = &out.summary;
        assert!(sm.counters.hold_halted_engine > 0);
        assert!(sm.counters.stale_slots > 0);
        // Every fill happened before the price went stale: halt at 2 s, max age 8 slots of 400 ms.
        let stale_after = 2 * S + (p.max_age_slots + 1) * p.slot_ms * NS_PER_MS;
        let late: Vec<_> = out
            .rows
            .windows(2)
            .filter(|w| {
                w[0].t_ns > stale_after && (w[1].inventory_sol - w[0].inventory_sol).abs() > 0.0
            })
            .collect();
        assert!(late.is_empty());
        assert!(sm.counters.organic_skipped_untradable > 0);
    }

    #[test]
    fn kill_switch_stops_quoting() {
        let mut m = flat_market(200.0, 30);
        // Steady fall with heavy taker selling into the pool: the pool keeps buying.
        for (i, f) in m.fair.iter_mut().enumerate() {
            *f = 200.0 * (1.0 - 2e-5 * i as f64 / 10.0);
        }
        for k in 0..3_000_u64 {
            m.prints.push(Print {
                t: k * 10 * NS_PER_MS,
                size_sol: 500.0,
                taker_buy: false,
            });
        }
        let p = Params {
            flow_share: 0.2,
            kill_usd: 50.0,
            hedge_threshold_usd: 1e12,
            hard_limit_usd: 1e12,
            ..params()
        };
        let out = simulate(&m, p).unwrap();
        let sm = &out.summary;
        let killed = sm.counters.killed_at_slot.expect("kill switch fired");
        // No fill after the kill slot.
        let kill_t = out.rows[(killed - 1) as usize].t_ns;
        let after: Vec<_> = out
            .rows
            .windows(2)
            .filter(|w| {
                w[0].t_ns >= kill_t && (w[1].inventory_sol - w[0].inventory_sol).abs() > 0.0
            })
            .collect();
        assert!(after.is_empty());
    }

    #[test]
    fn runs_on_recorded_fixtures() {
        use std::io::Write as _;
        let dir = tempfile::tempdir().unwrap();
        let fx = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures");
        for e in std::fs::read_dir(&fx).unwrap() {
            let path = e.unwrap().path();
            let feed = path.file_stem().unwrap().to_str().unwrap().to_owned();
            let out = dir.path().join(&feed).join("2026-10-05/00.jsonl.zst");
            std::fs::create_dir_all(out.parent().unwrap()).unwrap();
            let mut enc =
                zstd::stream::write::Encoder::new(std::fs::File::create(&out).unwrap(), 0).unwrap();
            enc.write_all(&std::fs::read(&path).unwrap()).unwrap();
            enc.finish().unwrap();
        }
        let m = load_market(dir.path(), None, None, 0).unwrap();
        assert!(!m.fair.is_empty());
        assert!(!m.prints.is_empty());
        // The fixtures are short; a 100 ms slot keeps a few slots in the window.
        let p = Params {
            slot_ms: 100,
            heartbeat_slots: 4,
            ..Params::default()
        };
        match simulate(&m, p) {
            Ok(out) => {
                assert!(out.summary.identity_error.abs() <= IDENTITY_TOL);
                let md = render(&out.summary, "fixtures");
                assert!(md.contains("PropAMM market-making backtest"));
            }
            // Fixture snippets may not overlap enough for a fair value at the start.
            Err(e) => assert!(e.to_string().contains("no fair value"), "{e}"),
        }
    }

    #[test]
    fn starts_delta_neutral() {
        let m = flat_market(200.0, 10);
        let out = simulate(&m, params()).unwrap();
        let sm = &out.summary;
        let last = out.rows.last().unwrap();
        assert!((last.perp_pos_sol + 100.0).abs() < 1e-9);
        assert!(last.net_delta_usd.abs() < 1e-6);
        // 100 SOL sold at the bid 199.99, 5 bps taker.
        assert!((sm.initial_hedge_fee - 100.0 * 199.99 * 5e-4).abs() < 1e-9);
        assert!((sm.hedge_fees - sm.initial_hedge_fee).abs() < 1e-12);
    }

    #[test]
    fn hard_limit_trips_on_pre_hedge_delta() {
        let mut m = flat_market(200.0, 20);
        for k in 0..200_u64 {
            m.prints.push(Print {
                t: k * 100 * NS_PER_MS,
                size_sol: 100.0,
                taker_buy: false,
            });
            m.perp_book.push((k * 100 * NS_PER_MS, 199.99, 200.01));
        }
        let p = Params {
            flow_share: 0.1,
            hedge_threshold_usd: 2_000.0,
            hard_limit_usd: 3_000.0,
            ..params()
        };
        let out = simulate(&m, p).unwrap();
        let sm = &out.summary;
        // Fills inside a slot push the delta past the limit before the slot-end hedge.
        assert!(sm.max_abs_pre_hedge_delta_usd > 3_000.0);
        assert!(sm.max_abs_net_delta_usd < 2_000.0);
        assert!(sm.counters.hard_limit_slots > 0);
        assert!(sm.largest_hedge_usd > 3_000.0);
    }

    #[test]
    fn decisions_only_see_past_fills() {
        let m = flat_market(200.0, 1);
        let mut s = sim(&m, params());
        let before = (s.base, s.quote);
        s.trader_buy(500 * NS_PER_MS, Flow::Organic, 1_000_000_000);
        let (b, q, _) = s.state_at(500 * NS_PER_MS - 1);
        assert_eq!((b, q), before);
        let (b, _, _) = s.state_at(500 * NS_PER_MS);
        assert_eq!(b, s.base);
    }

    #[test]
    fn iso_formats_utc() {
        assert_eq!(iso(0), "1970-01-01 00:00:00");
        assert_eq!(iso(1_791_125_027 * S), "2026-10-04 14:43:47");
    }
}
