//+------------------------------------------------------------------+
//|                                            KT5_PRICE_BRIDGE.mq5  |
//|  Read-only multi-symbol price feed -> KT5 Market Gateway.         |
//|                                                                  |
//|  This EA NEVER places, modifies, closes or reads trading orders.  |
//|  It contains no trade functions. It only reads quotes and symbol  |
//|  specifications and streams them over TCP (optionally TLS).       |
//|                                                                  |
//|  Protocol: docs/bridge-protocol.md (KT5 Bridge Protocol v1)       |
//|                                                                  |
//|  Setup: Tools > Options > Expert Advisors >                       |
//|    "Allow WebRequest for listed URL" -> add the gateway host.     |
//|  Attach to any one chart. Symbols are captured via CopyTicks,     |
//|  independent of the chart symbol.                                 |
//+------------------------------------------------------------------+
#property copyright "KT5"
#property version   "1.00"
#property description "KT5 read-only price bridge (no trading)"

input string InpGatewayHost      = "127.0.0.1";  // Gateway host
input uint   InpGatewayPort      = 7400;         // Gateway port
input bool   InpUseTLS           = false;        // Use TLS
input string InpSourceName       = "mt5-feed-1"; // Bridge source name (must exist in KT5)
input string InpApiKey           = "";           // Bridge API key (from KT5 CLI)
input string InpSymbols          = "EURUSD,GBPUSD,USDJPY,USDCHF,USDCAD,AUDUSD,NZDUSD,XAUUSD"; // Broker symbol names
input int    InpTimerMs          = 50;           // Poll interval (ms)
input int    InpHeartbeatMs      = 1000;         // Heartbeat interval (ms)
input int    InpRefreshMs        = 1000;         // Re-send unchanged quote after this quiet time (ms)
input int    InpRefreshMaxQuietS = 30;           // Stop refreshing if last real tick older than (s)
input int    InpMaxBackoffMs     = 30000;        // Max reconnect backoff (ms)
input int    InpTzRoundSec       = 900;          // Server UTC offset rounding (s)

#define KT5_PROTOCOL_VERSION   1
#define KT5_MAX_FRAME          65536
#define KT5_MAX_TICKS_PER_FRAME 200
#define KT5_WELCOME_TIMEOUT_MS 5000
#define KT5_SEQ_MULTIPLIER     1000000

struct SymState
  {
   string            name;
   int               digits;
   long              last_msc;       // server-time msc of the last tick sent
   int               sent_at_last;   // ticks already sent that share last_msc
   ulong             last_send_tc;   // GetTickCount64() of last send (real or refresh)
  };

SymState g_syms[];
int      g_sock            = INVALID_HANDLE;
bool     g_ready           = false;
long     g_session_ms      = 0;
long     g_seq             = 0;
long     g_tz_offset_s     = 0;
ulong    g_next_connect_tc = 0;
int      g_backoff_ms      = 1000;
ulong    g_last_hb_tc      = 0;
uchar    g_rx[];
string   g_items           = "";     // pending tick items (comma-joined)
int      g_item_count      = 0;
long     g_ticks_sent      = 0;

//+------------------------------------------------------------------+
int OnInit()
  {
   if(StringLen(InpApiKey) < 16)
     {
      Print("KT5: InpApiKey is required (create one with: python -m app.gateway.cli create-source)");
      return(INIT_PARAMETERS_INCORRECT);
     }
   string parts[];
   int n = StringSplit(InpSymbols, ',', parts);
   ArrayResize(g_syms, 0);
   for(int i = 0; i < n; i++)
     {
      string s = parts[i];
      StringTrimLeft(s);
      StringTrimRight(s);
      if(s == "")
         continue;
      if(!SymbolSelect(s, true))
        {
         PrintFormat("KT5: symbol %s not available on this terminal, skipped", s);
         continue;
        }
      int k = ArraySize(g_syms);
      ArrayResize(g_syms, k + 1);
      g_syms[k].name         = s;
      g_syms[k].digits       = (int)SymbolInfoInteger(s, SYMBOL_DIGITS);
      g_syms[k].last_msc     = 0;
      g_syms[k].sent_at_last = 0;
      g_syms[k].last_send_tc = 0;
     }
   if(ArraySize(g_syms) == 0)
     {
      Print("KT5: no valid symbols");
      return(INIT_PARAMETERS_INCORRECT);
     }
   MathSrand((uint)GetTickCount());
   if(!EventSetMillisecondTimer(InpTimerMs))
      return(INIT_FAILED);
   UpdateStatus("starting");
   return(INIT_SUCCEEDED);
  }

//+------------------------------------------------------------------+
void OnDeinit(const int reason)
  {
   EventKillTimer();
   Disconnect();
   Comment("");
  }

//+------------------------------------------------------------------+
void OnTick()
  {
   // driven by OnTimer for all symbols
  }

//+------------------------------------------------------------------+
void OnTimer()
  {
   if(g_sock == INVALID_HANDLE || !g_ready)
     {
      TryConnect();
      return;
     }
   if(!SocketIsConnected(g_sock))
     {
      ScheduleReconnect("connection lost");
      return;
     }
   if(!PumpTicks())
      return;
   if(GetTickCount64() - g_last_hb_tc >= (ulong)InpHeartbeatMs)
     {
      if(!SendHeartbeat())
         return;
     }
   DrainIncoming();
  }

//+------------------------------------------------------------------+
//| Connection management                                            |
//+------------------------------------------------------------------+
void TryConnect()
  {
   if(GetTickCount64() < g_next_connect_tc)
      return;
   Disconnect();
   UpdateStatus("connecting");

   g_sock = SocketCreate();
   if(g_sock == INVALID_HANDLE)
     {
      ScheduleReconnect(StringFormat("SocketCreate failed, error %d", GetLastError()));
      return;
     }
   if(!SocketConnect(g_sock, InpGatewayHost, InpGatewayPort, 5000))
     {
      ScheduleReconnect(StringFormat("connect to %s:%d failed, error %d (is the host in the allowed URL list?)",
                                     InpGatewayHost, InpGatewayPort, GetLastError()));
      return;
     }
   if(InpUseTLS && !SocketTlsHandshake(g_sock, InpGatewayHost))
     {
      ScheduleReconnect(StringFormat("TLS handshake failed, error %d", GetLastError()));
      return;
     }

   g_tz_offset_s = ServerUtcOffset();
   g_session_ms  = (long)TimeGMT() * 1000;
   long base     = g_session_ms * KT5_SEQ_MULTIPLIER;
   if(g_seq < base)
      g_seq = base;

   if(!SendFrame(BuildHello()))
      return;

   string reply;
   if(!WaitFrame(reply, KT5_WELCOME_TIMEOUT_MS))
     {
      ScheduleReconnect("no welcome from gateway");
      return;
     }
   if(StringFind(reply, "\"type\":\"welcome\"") < 0)
     {
      ScheduleReconnect("gateway refused: " + reply);
      return;
     }

   g_ready      = true;
   g_backoff_ms = 1000;
   PrintFormat("KT5: connected to %s:%d session=%I64d tz_offset=%I64ds", InpGatewayHost, InpGatewayPort,
               g_session_ms, g_tz_offset_s);

   for(int i = 0; i < ArraySize(g_syms); i++)
     {
      if(!SendFrame(BuildSpec(i)))
         return;
     }
   if(!SendSnapshot())
      return;
   if(!SendHeartbeat())
      return;
   UpdateStatus("streaming");
  }

//+------------------------------------------------------------------+
void ScheduleReconnect(const string reason)
  {
   Disconnect();
   int jitter = MathRand() % 250;
   g_next_connect_tc = GetTickCount64() + (ulong)(g_backoff_ms + jitter);
   PrintFormat("KT5: %s; reconnecting in %d ms", reason, g_backoff_ms + jitter);
   UpdateStatus("disconnected: " + reason);
   g_backoff_ms = MathMin(g_backoff_ms * 2, InpMaxBackoffMs);
  }

//+------------------------------------------------------------------+
void Disconnect()
  {
   if(g_sock != INVALID_HANDLE)
      SocketClose(g_sock);
   g_sock       = INVALID_HANDLE;
   g_ready      = false;
   g_items      = "";
   g_item_count = 0;
   ArrayResize(g_rx, 0);
  }

//+------------------------------------------------------------------+
//| Tick capture                                                     |
//+------------------------------------------------------------------+
// After (re)connect: send the current quote of every symbol as a refresh
// item and position each symbol's CopyTicks cursor at "now".
bool SendSnapshot()
  {
   for(int i = 0; i < ArraySize(g_syms); i++)
     {
      MqlTick t;
      if(!SymbolInfoTick(g_syms[i].name, t) || t.bid <= 0 || t.ask <= 0)
         continue;
      g_syms[i].last_msc     = t.time_msc;
      g_syms[i].sent_at_last = CountTicksAt(g_syms[i].name, t.time_msc);
      AddItem(i, t, true);
     }
   return(FlushItems());
  }

//+------------------------------------------------------------------+
int CountTicksAt(const string sym, const long msc)
  {
   MqlTick arr[];
   int got = CopyTicks(sym, arr, COPY_TICKS_INFO, (ulong)msc, 1000);
   int c = 0;
   for(int i = 0; i < got; i++)
      if(arr[i].time_msc == msc)
         c++;
   return(c);
  }

//+------------------------------------------------------------------+
bool PumpTicks()
  {
   bool session_connected = (bool)TerminalInfoInteger(TERMINAL_CONNECTED);
   for(int i = 0; i < ArraySize(g_syms); i++)
     {
      string sym = g_syms[i].name;
      bool sent_real = false;
      if(g_syms[i].last_msc > 0)
        {
         MqlTick arr[];
         int got = CopyTicks(sym, arr, COPY_TICKS_INFO, (ulong)g_syms[i].last_msc, 1000);
         int skip = g_syms[i].sent_at_last;
         for(int j = 0; j < got; j++)
           {
            if(arr[j].time_msc < g_syms[i].last_msc)
               continue;
            if(arr[j].time_msc == g_syms[i].last_msc && skip > 0)
              {
               skip--;
               continue;
              }
            if(arr[j].time_msc == g_syms[i].last_msc)
               g_syms[i].sent_at_last++;
            else
              {
               g_syms[i].last_msc     = arr[j].time_msc;
               g_syms[i].sent_at_last = 1;
              }
            if(arr[j].bid <= 0 || arr[j].ask <= 0)
               continue;
            AddItem(i, arr[j], false);
            sent_real = true;
            if(g_item_count >= KT5_MAX_TICKS_PER_FRAME && !FlushItems())
               return(false);
           }
        }
      else
        {
         MqlTick t;
         if(SymbolInfoTick(sym, t) && t.bid > 0 && t.ask > 0)
           {
            g_syms[i].last_msc     = t.time_msc;
            g_syms[i].sent_at_last = CountTicksAt(sym, t.time_msc);
            AddItem(i, t, true);
            sent_real = true;
           }
        }

      // keep a quiet-but-live symbol from going stale (see protocol doc)
      if(!sent_real && session_connected &&
         GetTickCount64() - g_syms[i].last_send_tc >= (ulong)InpRefreshMs)
        {
         MqlTick cur;
         if(SymbolInfoTick(sym, cur) && cur.bid > 0 && cur.ask > 0 &&
            IsQuoteSessionOpen(sym) &&
            ((long)TimeTradeServer() * 1000 - cur.time_msc) < (long)InpRefreshMaxQuietS * 1000)
           {
            AddItem(i, cur, true);
           }
        }
      if(g_item_count >= KT5_MAX_TICKS_PER_FRAME && !FlushItems())
         return(false);
     }
   return(FlushItems());
  }

//+------------------------------------------------------------------+
void AddItem(const int i, const MqlTick &t, const bool refresh)
  {
   string sym = g_syms[i].name;
   int    d   = g_syms[i].digits;
   double hi  = SymbolInfoDouble(sym, SYMBOL_BIDHIGH);
   double lo  = SymbolInfoDouble(sym, SYMBOL_BIDLOW);
   long   utc = t.time_msc - g_tz_offset_s * 1000;
   g_seq++;
   string item = StringFormat("[%I64d,\"%s\",\"%s\",\"%s\",\"%s\",\"%s\",%I64d,%d]",
                              g_seq, JsonEscape(sym),
                              DoubleToString(t.bid, d), DoubleToString(t.ask, d),
                              (hi > 0 ? DoubleToString(hi, d) : ""),
                              (lo > 0 ? DoubleToString(lo, d) : ""),
                              utc, (refresh ? 1 : 0));
   g_items = (g_item_count == 0) ? item : g_items + "," + item;
   g_item_count++;
   g_syms[i].last_send_tc = GetTickCount64();
  }

//+------------------------------------------------------------------+
bool FlushItems()
  {
   if(g_item_count == 0)
      return(true);
   string json = "{\"type\":\"ticks\",\"q\":[" + g_items + "]}";
   int count = g_item_count;
   g_items      = "";
   g_item_count = 0;
   if(!SendFrame(json))
      return(false);
   g_ticks_sent += count;
   return(true);
  }

//+------------------------------------------------------------------+
bool SendHeartbeat()
  {
   g_tz_offset_s = ServerUtcOffset();
   g_seq++;
   string json = StringFormat("{\"type\":\"hb\",\"seq\":%I64d,\"t\":%I64d,\"connected\":%s,\"tz\":%I64d}",
                              g_seq, (long)TimeGMT() * 1000,
                              (TerminalInfoInteger(TERMINAL_CONNECTED) ? "true" : "false"),
                              g_tz_offset_s);
   g_last_hb_tc = GetTickCount64();
   if(!SendFrame(json))
      return(false);
   UpdateStatus("streaming");
   return(true);
  }

//+------------------------------------------------------------------+
//| Message builders                                                 |
//+------------------------------------------------------------------+
string BuildHello()
  {
   string symbols = "";
   for(int i = 0; i < ArraySize(g_syms); i++)
      symbols += (i == 0 ? "" : ",") + "\"" + JsonEscape(g_syms[i].name) + "\"";
   return(StringFormat("{\"type\":\"hello\",\"v\":%d,\"source\":\"%s\",\"key\":\"%s\",\"session\":%I64d,"
                       "\"tz_offset_s\":%I64d,\"terminal\":{\"company\":\"%s\",\"server\":\"%s\","
                       "\"build\":%d,\"connected\":%s},\"symbols\":[%s]}",
                       KT5_PROTOCOL_VERSION, JsonEscape(InpSourceName), JsonEscape(InpApiKey), g_session_ms,
                       g_tz_offset_s,
                       JsonEscape(TerminalInfoString(TERMINAL_COMPANY)),
                       JsonEscape(AccountInfoString(ACCOUNT_SERVER)),
                       (int)TerminalInfoInteger(TERMINAL_BUILD),
                       (TerminalInfoInteger(TERMINAL_CONNECTED) ? "true" : "false"),
                       symbols));
  }

//+------------------------------------------------------------------+
string BuildSpec(const int i)
  {
   string s = g_syms[i].name;
   int    d = g_syms[i].digits;
   g_seq++;
   return(StringFormat("{\"type\":\"spec\",\"seq\":%I64d,\"spec\":{\"s\":\"%s\",\"digits\":%d,"
                       "\"point\":\"%s\",\"contract\":\"%s\",\"tick_size\":\"%s\",\"vmin\":\"%s\","
                       "\"vmax\":\"%s\",\"vstep\":\"%s\",\"base\":\"%s\",\"profit\":\"%s\",\"margin\":\"%s\"}}",
                       g_seq, JsonEscape(s), d,
                       Num(SymbolInfoDouble(s, SYMBOL_POINT)),
                       Num(SymbolInfoDouble(s, SYMBOL_TRADE_CONTRACT_SIZE)),
                       Num(SymbolInfoDouble(s, SYMBOL_TRADE_TICK_SIZE)),
                       Num(SymbolInfoDouble(s, SYMBOL_VOLUME_MIN)),
                       Num(SymbolInfoDouble(s, SYMBOL_VOLUME_MAX)),
                       Num(SymbolInfoDouble(s, SYMBOL_VOLUME_STEP)),
                       JsonEscape(SymbolInfoString(s, SYMBOL_CURRENCY_BASE)),
                       JsonEscape(SymbolInfoString(s, SYMBOL_CURRENCY_PROFIT)),
                       JsonEscape(SymbolInfoString(s, SYMBOL_CURRENCY_MARGIN))));
  }

//+------------------------------------------------------------------+
//| Framing / IO                                                     |
//+------------------------------------------------------------------+
bool SendFrame(const string json)
  {
   uchar body[];
   int n = StringToCharArray(json, body, 0, WHOLE_ARRAY, CP_UTF8);
   if(n > 0 && body[n - 1] == 0)
      n--;                                  // drop the terminating NUL
   if(n <= 0 || n > KT5_MAX_FRAME)
     {
      ScheduleReconnect(StringFormat("frame size %d out of range", n));
      return(false);
     }
   uchar frame[];
   ArrayResize(frame, n + 4);
   frame[0] = (uchar)((n >> 24) & 0xFF);
   frame[1] = (uchar)((n >> 16) & 0xFF);
   frame[2] = (uchar)((n >> 8) & 0xFF);
   frame[3] = (uchar)(n & 0xFF);
   ArrayCopy(frame, body, 4, 0, n);
   int sent = InpUseTLS ? SocketTlsSend(g_sock, frame, n + 4) : SocketSend(g_sock, frame, n + 4);
   if(sent != n + 4)
     {
      ScheduleReconnect(StringFormat("send failed (%d of %d bytes), error %d", sent, n + 4, GetLastError()));
      return(false);
     }
   return(true);
  }

//+------------------------------------------------------------------+
// Non-blocking read of whatever is available into g_rx. false = socket error.
bool FillRx()
  {
   uchar chunk[];
   int r = 0;
   if(InpUseTLS)
      r = SocketTlsReadAvailable(g_sock, chunk, 4096);
   else
     {
      uint avail = SocketIsReadable(g_sock);
      if(avail == 0)
         return(true);
      r = SocketRead(g_sock, chunk, (avail < 4096 ? avail : 4096), 10);
     }
   if(r < 0)
      return(false);
   if(r > 0)
     {
      int old = ArraySize(g_rx);
      ArrayResize(g_rx, old + r);
      ArrayCopy(g_rx, chunk, old, 0, r);
     }
   return(true);
  }

//+------------------------------------------------------------------+
// 1 = frame extracted, 0 = need more bytes, -1 = protocol error
int PopFrame(string &json)
  {
   int have = ArraySize(g_rx);
   if(have < 4)
      return(0);
   uint n = ((uint)g_rx[0] << 24) | ((uint)g_rx[1] << 16) | ((uint)g_rx[2] << 8) | (uint)g_rx[3];
   if(n == 0 || n > KT5_MAX_FRAME)
      return(-1);
   if((uint)have < n + 4)
      return(0);
   json = CharArrayToString(g_rx, 4, (int)n, CP_UTF8);
   ArrayRemove(g_rx, 0, (int)n + 4);
   return(1);
  }

//+------------------------------------------------------------------+
bool WaitFrame(string &json, const int timeout_ms)
  {
   ulong deadline = GetTickCount64() + (ulong)timeout_ms;
   while(GetTickCount64() < deadline)
     {
      if(!FillRx())
         return(false);
      int r = PopFrame(json);
      if(r == 1)
         return(true);
      if(r < 0)
         return(false);
      Sleep(10);
     }
   return(false);
  }

//+------------------------------------------------------------------+
void DrainIncoming()
  {
   if(!FillRx())
     {
      ScheduleReconnect("read failed");
      return;
     }
   string json;
   int r;
   while((r = PopFrame(json)) == 1)
     {
      if(StringFind(json, "\"type\":\"error\"") >= 0)
        {
         ScheduleReconnect("gateway error: " + json);
         return;
        }
     }
   if(r < 0)
      ScheduleReconnect("bad frame from gateway");
  }

//+------------------------------------------------------------------+
//| Helpers                                                          |
//+------------------------------------------------------------------+
long ServerUtcOffset()
  {
   long diff = (long)TimeTradeServer() - (long)TimeGMT();
   long step = (InpTzRoundSec > 0 ? InpTzRoundSec : 900);
   return((long)MathRound((double)diff / (double)step) * step);
  }

//+------------------------------------------------------------------+
bool IsQuoteSessionOpen(const string sym)
  {
   MqlDateTime dt;
   TimeToStruct(TimeTradeServer(), dt);
   long secs = dt.hour * 3600 + dt.min * 60 + dt.sec;
   datetime from, to;
   uint idx = 0;
   while(SymbolInfoSessionQuote(sym, (ENUM_DAY_OF_WEEK)dt.day_of_week, idx, from, to))
     {
      if(secs >= (long)from && secs < (long)to)
         return(true);
      idx++;
     }
   return(false);
  }

//+------------------------------------------------------------------+
string Num(const double v)
  {
   string s = DoubleToString(v, 8);
   if(StringFind(s, ".") >= 0)
     {
      int len = StringLen(s);
      while(len > 0 && StringGetCharacter(s, len - 1) == '0')
         len--;
      if(len > 0 && StringGetCharacter(s, len - 1) == '.')
         len--;
      s = StringSubstr(s, 0, len);
     }
   return(s);
  }

//+------------------------------------------------------------------+
string JsonEscape(const string s)
  {
   string out = "";
   int len = StringLen(s);
   for(int i = 0; i < len; i++)
     {
      ushort c = StringGetCharacter(s, i);
      if(c == '"')
         out += "\\\"";
      else
         if(c == '\\')
            out += "\\\\";
         else
            if(c < 0x20)
               out += StringFormat("\\u%04x", c);
            else
               out += ShortToString(c);
     }
   return(out);
  }

//+------------------------------------------------------------------+
void UpdateStatus(const string state)
  {
   Comment(StringFormat("KT5 PRICE BRIDGE (read-only)\nGateway: %s:%d %s\nState: %s\nSymbols: %d   Ticks sent: %I64d\nSeq: %I64d   TZ offset: %I64ds",
                        InpGatewayHost, InpGatewayPort, (InpUseTLS ? "TLS" : "plain"), state,
                        ArraySize(g_syms), g_ticks_sent, g_seq, g_tz_offset_s));
  }
//+------------------------------------------------------------------+
