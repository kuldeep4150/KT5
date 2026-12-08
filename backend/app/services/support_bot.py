"""The help bot: fixed answers about KT5, chosen by the words in a question.

It never guesses. A reported problem, a request for a person, or a question it has no answer for
goes to the team. Keep every answer true to how the platform really works."""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Reply:
    text: str
    to_staff: bool = False


HANDOVER = ("I've passed this to our support team. They will reply here, so check this chat later. "
            "Add any details that will help, but never your password or any code.")

# words or phrases that mean a person is needed (a word also matches its longer forms)
_HUMAN = ("human", "agent", "real person", "talk to", "speak to", "support team", "customer care", "call me",
          "manager", "complain", "scam", "fraud", "hack", "stolen", "missing", "not received", "not receive",
          "didnt receive", "not added", "not credit", "not showing", "not show", "not come", "not arrive", "stuck",
          "failed", "wrong address", "wrong network", "lost", "refund", "forgot", "reset my", "cant login",
          "cant log in", "cannot login", "cannot log in", "cant sign in", "cannot sign in", "problem", "issue",
          "error", "not working", "delete my account", "close my account")

# (keywords, answer). The topic with the most matching keywords wins; earlier topics win a tie.
_TOPICS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("should i buy", "should i sell", "advice", "signal", "predict", "will gold", "will the price", "guarantee",
      "which pair", "tip"),
     "I can't give trading or investment advice, and nobody can promise where a price will go. Trading with "
     "leverage can lose money quickly, so only use money you can afford to lose."),
    (("withdraw", "payout", "cash out"),
     "To withdraw: 1) Close your open trades; the money in your trading account returns to your main wallet by itself. "
     "2) Press Withdraw (USDT), choose TRC20 or BEP20, enter your own wallet address and the amount, and confirm "
     "with your password. The minimum is 10 USDT. Our team then checks and pays it; follow it under "
     "My withdrawals."),
    (("deposit", "add fund", "add money", "fund my", "top up", "usdt", "trc20", "bep20", "recharge"),
     "To add funds: open Funds and press Add funds (USDT). Choose TRC20 or BEP20, send USDT to the address shown "
     "(only on that network), then enter the amount and the transaction ID. After our team checks the payment it "
     "appears in your main wallet."),
    (("transfer", "wallet", "move money", "wallet id"),
     "Your main wallet has its own ID and holds your money in USD. Deposits arrive there. There is no "
     "transfer: any account you trade in uses your wallet money by itself, and it returns to the wallet when you have "
     "no open trades. Withdrawals are paid only from the wallet."),
    (("cent", "standard", "account type", "open account", "new account", "usc"),
     "There are two account types. A Standard account is in USD. A Cent account is in USC (100 USC = 1 USD), and "
     "1 cent lot equals 0.01 standard lot, so trades are much smaller. You can open one from Profile."),
    (("commission", "charge", "fee", "swap", "overnight", "spread", "cost"),
     "The costs are the spread, any commission charged when a trade is opened, and swap for positions held "
     "overnight. The order window shows the margin and commission before you send an order, and your history "
     "shows every charge."),
    (("leverage", "margin", "stop out", "stopout", "margin call", "liquidat"),
     "Leverage is shown next to your account number. Margin is the money held for open positions. If your margin "
     "level falls too far you get a margin call, and if it falls further positions are closed automatically "
     "(stop-out)."),
    (("stop loss", "take profit", "sl", "tp", "pending", "limit order", "stop order"),
     "You can set Stop Loss and Take Profit in the order window or on an open position. Limit and Stop orders wait "
     "until the price reaches the level you enter. You find them under Orders."),
    (("order", "trade", "buy", "sell", "lot", "position", "close"),
     "To trade, pick a symbol and press Buy or Sell, or use + Order. Set the lots and, if you wish, Stop Loss and "
     "Take Profit. Close a position from the list on the Trade or Portfolio screen. If an order is refused, the "
     "message tells you why."),
    (("password", "two step", "2fa", "authenticator", "secure", "security", "otp", "verification code"),
     "Open Profile to switch on two-step sign-in with an authenticator app. Never share your password or any code; "
     "our team will not ask for them. If you cannot sign in or forgot your password, press Talk to our team."),
    (("alert", "notification", "notify"),
     "Open Price Alerts from the profile menu, or press the bell on a symbol, and enter the price you want to be "
     "told about."),
    (("report", "history", "statement", "csv"),
     "Open Reports from the profile menu to see your trades and money movements and export them as a CSV file."),
    (("symbol", "market", "forex", "gold", "silver", "crypto", "bitcoin", "pair", "instrument"),
     "The symbols you can trade are listed in Market Watch. Search there, and use Edit to arrange your watchlists."),
    (("hello", "hi", "hey", "good morning", "good evening", "namaste", "help"),
     "Hello! I can help with deposits, the wallet, withdrawals, account types, orders, charges and security. "
     "Ask a question, or press Talk to our team."),
    (("thank", "thanks", "ok", "okay"), "You're welcome. Ask me anything else."),
)

QUESTIONS = ("How do I add funds?", "How do I withdraw?", "What is a Cent account?", "What charges apply?",
             "How do I set a stop loss?")


def _has(text: str, words: list[str], key: str) -> bool:
    if " " in key:
        return f" {key}" in text
    if len(key) <= 3:  # short words must match exactly: "hi" is not "high"
        return key in words
    return any(w.startswith(key) for w in words)


def answer(question: str) -> Reply:
    words = re.findall(r"[a-z0-9]+", question.lower().replace("'", "").replace("\u2019", ""))
    text = " " + " ".join(words)
    if any(_has(text, words, k) for k in _HUMAN):
        return Reply(HANDOVER, to_staff=True)
    scores = [(sum(_has(text, words, k) for k in keys), -i, reply) for i, (keys, reply) in enumerate(_TOPICS)]
    score, _, reply = max(scores)
    return Reply(reply) if score else Reply(HANDOVER, to_staff=True)
