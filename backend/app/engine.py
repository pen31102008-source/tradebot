import sqlite3
from datetime import date
from .config import settings

class PaperEngine:
    def __init__(self):
        self.db = sqlite3.connect(settings.database_path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, message TEXT, kind TEXT)")
        self.db.execute("CREATE TABLE IF NOT EXISTS positions(address TEXT PRIMARY KEY, symbol TEXT, entry_price REAL, current_price REAL, quantity REAL, invested_usd REAL)")
        self.db.commit(); self.balance = settings.starting_balance_usd; self.running = False; self.day = date.today(); self.day_start_equity = self.balance
    def event(self, message, kind="info"):
        self.db.execute("INSERT INTO events(message,kind) VALUES(?,?)", (message,kind)); self.db.commit()
    def positions(self): return [dict(r) for r in self.db.execute("SELECT * FROM positions").fetchall()]
    def equity(self): return self.balance + sum(p["current_price"]*p["quantity"] for p in self.positions())
    def dashboard(self):
        pnl=self.equity()-settings.starting_balance_usd
        return {"mode":"PAPER","bot_running":self.running,"balance_usd":round(self.balance,2),"equity_usd":round(self.equity(),2),"pnl_usd":round(pnl,2),"pnl_pct":round(pnl/settings.starting_balance_usd*100,2),"positions":self.positions(),"recent_events":[dict(r) for r in self.db.execute("SELECT * FROM events ORDER BY id DESC LIMIT 12")]}
    def start(self): self.running=True; self.event("Paper bot started", "success")
    def stop(self): self.running=False; self.event("Paper bot stopped", "warning")
    def update(self,pairs):
        by={p.address:p for p in pairs}
        for pos in self.positions():
            if pos["address"] in by:
                price=by[pos["address"]].price_usd
                self.db.execute("UPDATE positions SET current_price=? WHERE address=?",(price,pos["address"]))
                change=price/pos["entry_price"]-1 if pos["entry_price"] else 0
                if change <= -settings.stop_loss_pct or change >= settings.take_profit_pct:
                    proceeds=price*pos["quantity"]; self.balance+=proceeds
                    self.db.execute("DELETE FROM positions WHERE address=?",(pos["address"]))
                    self.event(f"Paper exit {pos['symbol']} at ${proceeds:.2f}","trade")
        self.db.commit()
        if not self.running or not settings.auto_paper_enabled: return
        if self.equity() <= self.day_start_equity*(1-settings.daily_loss_limit_pct): self.stop(); return
        open_pos=self.positions();
        if len(open_pos)>=settings.max_open_positions: return
        for p in pairs:
            amount=settings.starting_balance_usd*settings.max_position_pct
            if p.address in {x["address"] for x in open_pos} or p.liquidity_usd<10000 or p.volume_24h_usd<5000 or p.score<55 or p.price_usd<=0: continue
            if self.balance<amount: return
            self.balance-=amount; self.db.execute("INSERT OR IGNORE INTO positions VALUES(?,?,?,?,?,?)",(p.address,p.symbol,p.price_usd,p.price_usd,amount/p.price_usd,amount)); self.db.commit(); self.event(f"Paper buy {p.symbol} ${amount:.2f}","trade"); break
