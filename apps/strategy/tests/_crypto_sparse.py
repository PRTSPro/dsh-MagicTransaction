CONFIG = {'name':'sp','freq':'5min','period':['20260901','20261004'],'universe':['crypto:BTCUSDT']}
REQUIRES = {'fields': [], 'warmup_bars': 0}
def signals(ctx):
    return ctx.sql_signal(
        "SELECT ts_code, time, 1 AS signal FROM bars "
        "WHERE time = (SELECT min(time) FROM bars) "
        "UNION ALL "
        "SELECT ts_code, time, 0 AS signal FROM bars "
        "WHERE time = (SELECT max(time) FROM bars)")
