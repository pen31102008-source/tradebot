"""Create user-isolated portfolios and trading records."""
from alembic import op
import sqlalchemy as sa

revision = "0001_user_isolated_schema"
down_revision = None
branch_labels = None
depends_on = None

def upgrade():
    op.create_table("users", sa.Column("id", sa.String(36), primary_key=True), sa.Column("email", sa.String(254), nullable=False, unique=True), sa.Column("password_hash", sa.String(512), nullable=False), sa.Column("email_verified", sa.Boolean(), nullable=False, server_default=sa.false()), sa.Column("created_at", sa.DateTime(timezone=True), nullable=False))
    op.create_index("ix_users_email", "users", ["email"], unique=True)
    op.create_table("portfolios", sa.Column("id", sa.String(36), primary_key=True), sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True), sa.Column("starting_balance_usd", sa.Numeric(18, 8), nullable=False), sa.Column("cash_balance_usd", sa.Numeric(18, 8), nullable=False), sa.Column("mode", sa.String(16), nullable=False), sa.Column("is_running", sa.Boolean(), nullable=False, server_default=sa.false()), sa.Column("created_at", sa.DateTime(timezone=True), nullable=False), sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False), sa.Column("daily_start_equity_usd", sa.Numeric(18, 8), nullable=False), sa.Column("risk_day", sa.Date(), nullable=False))
    op.create_index("ix_portfolios_user_id", "portfolios", ["user_id"], unique=True)
    op.create_table("positions", sa.Column("id", sa.String(36), primary_key=True), sa.Column("portfolio_id", sa.String(36), sa.ForeignKey("portfolios.id", ondelete="CASCADE"), nullable=False), sa.Column("token_address", sa.String(64), nullable=False), sa.Column("symbol", sa.String(32), nullable=False), sa.Column("entry_price_usd", sa.Numeric(28, 12), nullable=False), sa.Column("current_price_usd", sa.Numeric(28, 12), nullable=False), sa.Column("quantity", sa.Numeric(36, 12), nullable=False), sa.Column("invested_usd", sa.Numeric(18, 8), nullable=False), sa.Column("status", sa.String(16), nullable=False), sa.Column("opened_at", sa.DateTime(timezone=True), nullable=False), sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_positions_portfolio_id", "positions", ["portfolio_id"])
    op.create_index("ix_positions_portfolio_status", "positions", ["portfolio_id", "status"])
    op.create_index("ix_positions_portfolio_token", "positions", ["portfolio_id", "token_address", "status"])
    op.create_table("trade_events", sa.Column("id", sa.String(36), primary_key=True), sa.Column("portfolio_id", sa.String(36), sa.ForeignKey("portfolios.id", ondelete="CASCADE"), nullable=False), sa.Column("kind", sa.String(24), nullable=False), sa.Column("message", sa.Text(), nullable=False), sa.Column("token_address", sa.String(64), nullable=True), sa.Column("amount_usd", sa.Numeric(18, 8), nullable=True), sa.Column("created_at", sa.DateTime(timezone=True), nullable=False))
    op.create_index("ix_trade_events_portfolio_id", "trade_events", ["portfolio_id"])
    op.create_index("ix_trade_events_portfolio_created", "trade_events", ["portfolio_id", "created_at"])
    op.create_table("user_settings", sa.Column("id", sa.String(36), primary_key=True), sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True), sa.Column("max_position_pct", sa.Numeric(6, 4), nullable=False), sa.Column("max_open_positions", sa.Integer(), nullable=False), sa.Column("daily_loss_limit_pct", sa.Numeric(6, 4), nullable=False), sa.Column("stop_loss_pct", sa.Numeric(6, 4), nullable=False), sa.Column("take_profit_pct", sa.Numeric(6, 4), nullable=False), sa.Column("auto_paper_enabled", sa.Boolean(), nullable=False, server_default=sa.true()))
    op.create_index("ix_user_settings_user_id", "user_settings", ["user_id"], unique=True)
    op.create_table("telegram_links", sa.Column("id", sa.String(36), primary_key=True), sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True), sa.Column("telegram_user_id", sa.String(32), nullable=True, unique=True), sa.Column("linking_code_hash", sa.String(128), nullable=True), sa.Column("linking_code_expires_at", sa.DateTime(timezone=True), nullable=True), sa.Column("linked_at", sa.DateTime(timezone=True), nullable=True), sa.Column("login_code_hash", sa.String(128), nullable=True), sa.Column("login_code_expires_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_telegram_links_user_id", "telegram_links", ["user_id"], unique=True)
    op.create_table("notification_preferences", sa.Column("id", sa.String(36), primary_key=True), sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True), sa.Column("new_tokens", sa.Boolean(), nullable=False, server_default=sa.true()), sa.Column("trade_opened", sa.Boolean(), nullable=False, server_default=sa.true()), sa.Column("trade_closed", sa.Boolean(), nullable=False, server_default=sa.true()), sa.Column("stop_loss_take_profit", sa.Boolean(), nullable=False, server_default=sa.true()), sa.Column("errors_and_stops", sa.Boolean(), nullable=False, server_default=sa.true()))

def downgrade():
    op.drop_table("notification_preferences")
    op.drop_index("ix_telegram_links_user_id", table_name="telegram_links")
    op.drop_table("telegram_links")
    op.drop_index("ix_user_settings_user_id", table_name="user_settings")
    op.drop_table("user_settings")
    op.drop_index("ix_trade_events_portfolio_created", table_name="trade_events")
    op.drop_index("ix_trade_events_portfolio_id", table_name="trade_events")
    op.drop_table("trade_events")
    op.drop_index("ix_positions_portfolio_token", table_name="positions")
    op.drop_index("ix_positions_portfolio_status", table_name="positions")
    op.drop_index("ix_positions_portfolio_id", table_name="positions")
    op.drop_table("positions")
    op.drop_index("ix_portfolios_user_id", table_name="portfolios")
    op.drop_table("portfolios")
    op.drop_index("ix_users_email", table_name="users")
    op.drop_table("users")
