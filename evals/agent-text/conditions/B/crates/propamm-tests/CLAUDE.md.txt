# propamm-tests

- LiteSVM `warp_to_slot` only sets `Clock.slot`; set `unix_timestamp` via `get_sysvar`/`set_sysvar` if a test needs time. CU comes from `meta.compute_units_consumed`.
