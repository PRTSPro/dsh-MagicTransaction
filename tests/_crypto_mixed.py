CONFIG = {'name':'x','freq':'60min','period':['20260101','20261002'],'universe':['crypto:BTCUSDT','pool:csi300_pit']}
REQUIRES = {'fields': []}
def signals(ctx): return ctx.sql_signal('SELECT ts_code,time,0 AS signal FROM bars')
