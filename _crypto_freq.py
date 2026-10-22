CONFIG = {'name':'x','freq':'day','period':['20260101','20261002'],'universe':['crypto:BTCUSDT']}
REQUIRES = {'fields': []}
def signals(ctx): return ctx.sql_signal('SELECT ts_code,time,0 AS signal FROM bars')
