# **Polymarket 15M BTC Momentum Bot (SOTA V2.1.2 \- Final Production)**

## **1\. System Overview**

**Objective:** Automate high-probability scalping on Polymarket 15-minute Bitcoin Epochs.

**Core Philosophy:** **"Defensive Alpha"**. The system prioritizes capital preservation via strict mathematical gates (Volatility Floor, Time Floor, Friction-Aware EV) and executes only when the edge is statistically significant.

**Critical Constraint:** **Single-Bullet Policy** (Max 1 confirmed trade per epoch).

## **2\. Technical Architecture**

* **Language:** Python 3.10+ (Asyncio).  
* **Data Source:** Polymarket RTDS (WebSocket) \+ numpy (Vectorized Math).  
* **Execution:** py\_clob\_client \+ Atomic State Machine.  
* **Latency Goal:** Internal processing \< 50ms; Tick-to-Trade \< 200ms.

## ---

**3\. Mathematical Core (The Pricing Engine)**

### **A. Robust Data & Volatility**

**Goal:** Prevent signal hallucinations during low liquidity or expiry convergence.

1. **Effective Time Floor ($m\_{eff}$):**  
   * **Input:** $m$ (Minutes remaining in epoch).  
   * **Logic:** $m\_{eff} \= \\max(m, 0.25)$  
   * *Why:* Prevents division-by-zero and fake confidence spikes in the last 15 seconds.  
2. **Floored Volatility ($\\sigma\_{used}$):**  
   * **Input:** Log returns $r\_t \= \\ln(P\_t / P\_{t-1})$ over last 60s (sampled at 1Hz).  
   * **Raw Calculation:** $\\sigma\_{1m} \= \\text{std}(r\_t) \\times \\sqrt{60}$.  
   * **Floor:** $\\sigma\_{floor} \= 0.00015$ (Empirical minimum noise).  
   * **Final:** $\\sigma\_{used} \= \\max(\\sigma\_{1m}, \\sigma\_{floor})$

### **B. The Two Buffers (V2.1.2 Split)**

**Goal:** Distinguish between "Entry Safety" (Static \+ Vol) and "Toxic Stop" (Vol only).

1. **Vol Component (Dynamic):**  
   $$B\_{vol} \= k \\cdot P\_{now} \\cdot \\sigma\_{used} \\cdot \\sqrt{m\_{eff}}$$  
   * $k \= 3.0$ (Confidence Factor).  
2. **Entry Buffer (Gamma Shield):**  
   $$B\_{entry} \= \\delta\_{oracle} \+ B\_{vol}$$  
   * $\\delta\_{oracle} \= 15.0$ (USD, Base Oracle Lag).  
   * **Gate:** IF $|P\_{now} \- \\text{Strike}| \< B\_{entry}$: **LOCK TRADING**.  
3. **Toxic Threshold (Stop Trigger):**  
   $$T\_{toxic} \= \\text{clamp}(0.5 \\times B\_{vol}, 20, 120)$$  
   * *Note:* Excludes $\\delta\_{oracle}$. Based purely on market volatility.

### **C. Symmetric Drift-Adjusted Probability**

**Goal:** Model trend while dampening "V-Shape" reversals.

1. **Raw Trend ($b$):** Linear regression slope ($\\$/min$) over last 5 mins.  
2. **Symmetric Dampener:**  
   * Calculate drawdown\_from\_high\_5m and bounce\_from\_low\_5m.  
   * **IF** drawdown \> threshold: Suppress **UP** drift ($\\mu \= b \\times 0.3$ or $0$).  
   * **IF** bounce \> threshold: Suppress **DOWN** drift.  
3. **Clamping:** $\\mu\_{cap} \= 2.0 \\cdot P\_{now} \\cdot \\sigma\_{used}$.  
4. **Z-Score:**  
   $$Z \= \\frac{(P\_{now} \- \\text{Strike}) \+ (\\mu\_{final} \\cdot m\_{eff})}{P\_{now} \\cdot \\sigma\_{used} \\cdot \\sqrt{m\_{eff}}}$$  
5. **Win Probability:** $p\_{win} \= \\Phi(Z)$

## ---

**4\. Decision Engine (The Auditor)**

### **Friction-Inclusive EV Gate (V2.1.2 Units Fix)**

**Goal:** Ensure positive expectancy in **Probability Space \[0, 1\]**.

1. **Cost Model ($c\_{prob}$):**  
   * *All inputs normalized to probability units (0.01 \= 1%).*  
   * Maker\_Friction \= 0.003 (0.3% est. adverse selection).  
   * Spread \= $BestAsk \- BestBid$ (in price units).  
   * Slippage \= Estimated impact for trade size.  
   * $c\_{dynamic} \= \\text{Spread} \+ \\text{Maker\\\_Friction} \+ \\text{Slippage}$.  
   * $c\_{final} \= \\max(0.02, c\_{dynamic})$ (Floor at 2%).  
2. **Execution Price Gate:**  
   * **Metric:** $Q\_{exec}$ \= Weighted Average Price for trade\_size from Orderbook Depth. (Do NOT use just Best\_Ask).  
   * **Min Edge:** $m\_0 \= 0.01$ (1%).  
   * **Max Permissible Price:**  
     $$\\text{Limit}\_{max} \= p\_{win} \- (c\_{final} \+ m\_0)$$  
3. **Final Check:**  
   * **IF** $Q\_{exec} \> \\text{Limit}\_{max}$: **ABORT** (Negative EV).  
   * **ELSE**: Proceed to Execution.

## ---

**5\. Execution Engine (Atomic & Stable)**

### **A. Robust Single-Bullet Rule (V2.1.2 Fix)**

* **Variable:** epoch\_has\_confirmed\_entry (Boolean).  
* **Logic:**  
  1. Reset to False at Epoch Start.  
  2. **Submit Order.** (Do NOT set True yet).  
  3. **Verify Status:** Poll API or listen for "Order Placed/Open" event.  
  4. **On Confirmation:** Set epoch\_has\_confirmed\_entry \= True.  
  5. **Gate:** If True: REJECT all new entry signals.

### **B. Stable Toxic Flow Reference**

**Goal:** Consistent stop-loss that doesn't "run away" with chasing.

* **At Decision Time ($T\_0$):**  
  * Freeze Ref\_Price \= P\_{now}.  
  * Calculate Kill\_Threshold \= T\_{toxic} (derived from $B\_{vol}$).  
  * Set Kill\_Level based on direction (e.g., Long: Ref \- Threshold).  
* **During Chasing Loop:**  
  * **IF** $P\_{now}$ crosses Kill\_Level: **EMERGENCY CANCEL**.  
  * Do **NOT** update Kill\_Level even if you chase the price up.

### **C. Atomic State Machine**

1. **IDLE:**  
   * Check epoch\_has\_confirmed\_entry. If True, sleep.  
   * Check Signal. If Valid \-\> Snapshot Ref\_Price, Transition to PLACING.  
2. **PLACING:**  
   * Post Order. Transition to VERIFYING.  
3. **VERIFYING:**  
   * Check if Order is OPEN.  
   * If Open \-\> Set epoch\_has\_confirmed\_entry \= True, Transition to MONITORING.  
   * If Rejected/Closed \-\> Back to IDLE (Retry allowed if logic permits).  
4. **MONITORING (Chasing):**  
   * Check **Toxic Flow** (Priority 1).  
   * Check **Chase Limits** (Max 3 retries, Max 2 ticks).  
   * Check **EV Validity** ($Q\_{exec} \< \\text{Limit}\_{max}$).  
5. **REPLACING (Atomic):**  
   * Cancel \-\> Await(1.5s) \-\> Check State \-\> Replace.

## ---

**6\. Implementation Roadmap**

### **Phase 1: Calibration (Data Recorder)**

**Objective:** Calibrate $\\delta\_{oracle}$ and $\\sigma\_{floor}$.

* **Action:** Run script for 3-7 days (covering weekend & volatile hours).  
* **Log:** Timestamp, RTDS\_Price, Resolution\_Price, Sigma\_1m.  
* **Output:** refined delta\_oracle (95th percentile of error) and sigma\_floor.

### **Phase 2: Paper Trading (V2.1.2 Logic)**

**Objective:** Verify the "No-Trade Zone" and "Toxic Stop" logic.

* **Success Metric:**  
  * Zero trades executed inside $B\_{entry}$.  
  * Toxic stops trigger correctly on sudden reversals.

### **Phase 3: Live Trading (Production)**

**Objective:** Real money execution.

* **Risk Constraints:**  
  * Max Position: Fixed USD amount (e.g., $50).  
  * **SAFE\_MODE:** If 2 consecutive atomic timeouts occur, disable bot for 1 hour.  
  * **Daily Stop:** Stop trading if daily loss \> 20% of allocated capital.