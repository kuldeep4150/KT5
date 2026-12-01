/* Wire types. Money, prices and volumes are decimal STRINGS from the server. */
export type Side = "BUY" | "SELL";
export type OrderType = "BUY" | "SELL" | "BUY_LIMIT" | "SELL_LIMIT" | "BUY_STOP" | "SELL_STOP";
export type QuoteStatus = "OK" | "SUSPECT" | "STALE";
export type Timeframe = "M1" | "M5" | "M15" | "M30" | "H1" | "H4" | "D1" | "W1" | "MN";

export interface Quote {
  s: string; b: string; a: string; h: string | null; l: string | null; sp: number; t: number; st: QuoteStatus;
}
export interface Spec {
  symbol: string; description: string; digits: number; point: string; contract_size: string;
  volume_min: string; volume_max: string; volume_step: string; stops_level_points: number;
  max_deviation_points: number;
  base_currency: string; profit_currency: string; margin_currency: string; trade_mode: string;
  asset_class?: string;
}
export interface Bar { t: number; o: string; h: string; l: string; c: string; v: number }
export interface Account {
  login: number; account_type: "STANDARD" | "CENT"; currency: string; group: string; leverage: number;
  status: string; trade_allowed: boolean; balance: string; credit: string;
}
export interface AccountState {
  login: number; currency: string; balance: string; credit: string; floating: string; swap: string;
  equity: string; margin: string; free_margin: string; margin_level: string | null; complete: boolean;
  margin_call: boolean; unpriced: string[];
}
export interface Position {
  ticket: number; symbol: string; side: Side; volume: string; price_open: string; sl: string | null;
  tp: string | null; margin: string; commission: string; swap: string; opened_at: string;
  price_current: string | null; profit: string | null;
}
export interface Order {
  ticket: number; symbol: string; type: OrderType; action: "OPEN" | "CLOSE"; state: string; reason: string;
  volume_initial: string; price_trigger: string | null; price_fill: string | null; sl: string | null;
  tp: string | null; time_in_force: string; position_ticket: number | null; reject_code: string | null;
  reject_message: string | null; created_at: string; done_at: string | null;
}
export interface Deal {
  ticket: number; order_ticket: number; position_ticket: number; symbol: string; side: Side; entry: "IN" | "OUT";
  reason: string; volume: string; price: string; slippage_points: string | null; profit: string;
  commission: string; swap: string; executed_at: string;
}
export interface LedgerLine {
  entry_id: number; posted_at: string; entry_type: string; description: string; ledger: "BALANCE" | "CREDIT";
  amount: string; balance_after: string;
}
export interface ExecResult {
  order_ticket: number; state: string; position_ticket: number | null; deal_ticket: number | null;
  price: string | null; volume: string; slippage_points: string | null; profit: string | null; balance: string;
  replay: boolean;
}
export interface OrderCheck {
  symbol: string; price: string | null; price_live: boolean; margin: string | null; commission: string | null;
  free_margin: string | null; free_margin_after: string | null; leverage: number | null; ok: boolean;
  error: string | null; message: string | null;
}
export interface OrderBody {
  symbol: string; type: OrderType; volume: string; price?: string; sl?: string; tp?: string;
  deviation?: number; time_in_force?: "GTC" | "DAY"; client_request_id?: string;
}
export interface PriceAlert {
  id: number; symbol: string; direction: "ABOVE" | "BELOW"; price: string; note: string | null;
  status: "ACTIVE" | "TRIGGERED"; created_at: string; triggered_at: string | null; triggered_price: string | null;
}
export interface Notice {
  id: string; kind: "ALERT" | "FILL" | "CLOSE" | "ORDER" | "RISK" | "FUNDS"; at: string; title: string; text: string;
  symbol: string | null; login: number | null;
}
export interface WalletInfo { network: "TRC20" | "BEP20"; address: string; qr: string | null; min_amount: string }
export interface AdminWallet extends WalletInfo { active: boolean; updated_at: string }
export interface MyDeposit {
  id: number; login: number | null; network: "TRC20" | "BEP20"; address: string; tx_hash: string; amount: string;
  status: "PENDING" | "APPROVED" | "REJECTED"; credited: string | null; comment: string | null;
  created_at: string; decided_at: string | null;
}
export interface AdminDeposit extends MyDeposit {
  email: string; name: string; wallet: number | null; address_is_current: boolean; own: boolean;
}
export interface MyWithdrawal {
  id: number; login: number | null; network: "TRC20" | "BEP20"; address: string; amount: string;
  status: "PENDING" | "PAID" | "REJECTED"; tx_hash: string | null; comment: string | null;
  created_at: string; decided_at: string | null;
}
export interface AdminWithdrawal extends MyWithdrawal { email: string; name: string; wallet: number | null; own: boolean }
export interface WalletLine {
  entry_id: number; at: string; type: string; description: string; login: number | null;
  amount: string; balance_after: string;
}
export interface MainWallet { number: number; balance: string; currency: string; history: WalletLine[] }
export interface TransferResult { entry_id: number; created: boolean; wallet_balance: string; account_balance: string }
