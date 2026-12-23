import { useState } from "react";
import { ArrowDownLeft, ArrowUpRight, Copy, RefreshCw, Upload } from "lucide-react";
import { apiFetch } from "../api";
import { formatBr, t } from "../i18n";
import type { Lang, WalletData } from "../types";

interface Props {
  lang: Lang;
  wallet: WalletData | null;
  initialDepositShortfallMinor: number | null;
  onRefresh: () => void;
}

export function WalletView({
  lang,
  wallet,
  initialDepositShortfallMinor,
  onRefresh,
}: Props) {
  const [subTab, setSubTab] = useState<"balance" | "transactions">("balance");
  const [mode, setMode] = useState<"none" | "deposit" | "withdraw">(
    initialDepositShortfallMinor ? "deposit" : "none"
  );
  const [txRef, setTxRef] = useState("");
  const [expectedAmt, setExpectedAmt] = useState(
    initialDepositShortfallMinor ? String(Math.ceil(initialDepositShortfallMinor / 100)) : ""
  );
  const [screenshot, setScreenshot] = useState<File | null>(null);
  const [withdrawAmt, setWithdrawAmt] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);

  const mainBal = wallet?.main_balance_minor || 0;
  const reservedBal = wallet?.reserved_balance_minor || 0;
  const totalBal = mainBal + reservedBal;

  const copyMerchant = () => {
    if (!wallet?.telebirr_merchant_phone) return;
    navigator.clipboard?.writeText(wallet.telebirr_merchant_phone);
    setMsg(`Copied ${wallet.telebirr_merchant_phone}`);
  };

  const submitTxClaim = async () => {
    if (!txRef.trim()) return;
    setBusy(true);
    setMsg(null);
    try {
      const res = await apiFetch<{
        deposit_code: string;
        status: string;
        credited_amount_minor: number | null;
      }>("/api/wallet/deposits/claim-tx", {
        method: "POST",
        body: JSON.stringify({
          tx_ref: txRef.trim(),
          expected_amount_etb: expectedAmt.trim() || null,
        }),
      });
      setMsg(
        res.status === "approved"
          ? `Credited +${formatBr(res.credited_amount_minor || 0)} immediately!`
          : `Saved Tx ID (${res.deposit_code}). Balance will auto-credit as soon as our Telebirr SMS arrives.`
      );
      setTxRef("");
      onRefresh();
    } catch (err) {
      setMsg(err instanceof Error ? err.message : "Failed to submit Tx ID");
    } finally {
      setBusy(false);
    }
  };

  const submitScreenshot = async () => {
    if (!screenshot) return;
    setBusy(true);
    setMsg(null);
    try {
      const fd = new FormData();
      fd.append("file", screenshot);
      if (expectedAmt.trim()) fd.append("expected_amount_etb", expectedAmt.trim());
      if (txRef.trim()) fd.append("claimed_tx_ref", txRef.trim());
      const res = await apiFetch<{ deposit_code: string }>(
        "/api/wallet/deposits/screenshot",
        { method: "POST", body: fd }
      );
      setMsg(`Screenshot submitted (${res.deposit_code}) for admin review.`);
      setScreenshot(null);
      onRefresh();
    } catch (err) {
      setMsg(err instanceof Error ? err.message : "Upload failed");
    } finally {
      setBusy(false);
    }
  };

  const submitWithdraw = async () => {
    if (!withdrawAmt.trim()) return;
    setBusy(true);
    setMsg(null);
    try {
      const res = await apiFetch<{ withdrawal_code: string; amount_minor: number }>(
        "/api/wallet/withdraw",
        {
          method: "POST",
          body: JSON.stringify({ amount_etb: withdrawAmt.trim() }),
        }
      );
      setMsg(
        `Withdrawal ${res.withdrawal_code} (${formatBr(res.amount_minor)}) submitted! Funds moved to Reserved until admin sends Telebirr.`
      );
      setWithdrawAmt("");
      onRefresh();
    } catch (err) {
      setMsg(err instanceof Error ? err.message : "Withdrawal failed");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-4 pb-24">
      <div className="rounded-2xl bg-gradient-to-br from-blue-600 via-teal-600 to-emerald-600 p-4 text-white shadow-lg">
        <div className="flex items-start justify-between">
          <div>
            <div className="text-xs font-semibold text-white/80">
              {t(lang, "totalBalance")}
            </div>
            <div className="mt-1 text-3xl font-extrabold">{formatBr(totalBal)}</div>
          </div>
          <button
            onClick={onRefresh}
            className="inline-flex items-center gap-1 rounded-full bg-white/15 px-3 py-1.5 text-xs font-bold"
          >
            <RefreshCw className="h-3.5 w-3.5" /> {t(lang, "refresh")}
          </button>
        </div>

        <div className="mt-4 grid grid-cols-2 rounded-xl bg-black/15 p-1">
          <button
            onClick={() => setSubTab("balance")}
            className={`rounded-lg py-1.5 text-xs font-bold transition ${
              subTab === "balance" ? "bg-white text-slate-900 shadow" : "text-white/90"
            }`}
          >
            {t(lang, "balanceTab")}
          </button>
          <button
            onClick={() => setSubTab("transactions")}
            className={`rounded-lg py-1.5 text-xs font-bold transition ${
              subTab === "transactions" ? "bg-white text-slate-900 shadow" : "text-white/90"
            }`}
          >
            {t(lang, "transactionsTab")}
          </button>
        </div>
      </div>

      {subTab === "balance" ? (
        <>
          <div className="grid grid-cols-2 gap-3">
            <div className="rounded-2xl border border-slate-200 bg-white p-3.5 shadow-sm dark:border-slate-800 dark:bg-slate-900">
              <div className="text-[11px] font-semibold text-slate-500">
                {t(lang, "mainBalance")}
              </div>
              <div className="mt-1 text-xl font-extrabold text-slate-900 dark:text-white">
                {formatBr(mainBal)}
              </div>
            </div>
            <div className="rounded-2xl border border-slate-200 bg-white p-3.5 shadow-sm dark:border-slate-800 dark:bg-slate-900">
              <div className="text-[11px] font-semibold text-slate-500">
                {t(lang, "reservedBalance")}
              </div>
              <div className="mt-1 text-xl font-extrabold text-amber-600 dark:text-amber-400">
                {formatBr(reservedBal)}
              </div>
            </div>
          </div>

          <div className="grid grid-cols-2 gap-3">
            <button
              onClick={() => {
                setMode(mode === "deposit" ? "none" : "deposit");
                setMsg(null);
              }}
              className="flex items-center justify-center gap-1.5 rounded-xl bg-emerald-600 py-3 text-sm font-bold text-white shadow"
            >
              <ArrowDownLeft className="h-4 w-4" /> {t(lang, "depositMoney")}
            </button>
            <button
              onClick={() => {
                setMode(mode === "withdraw" ? "none" : "withdraw");
                setMsg(null);
              }}
              className="flex items-center justify-center gap-1.5 rounded-xl bg-gradient-to-r from-blue-600 to-teal-600 py-3 text-sm font-bold text-white shadow"
            >
              <ArrowUpRight className="h-4 w-4" /> {t(lang, "withdrawMoney")}
            </button>
          </div>

          {msg && (
            <div className="rounded-xl border border-teal-200 bg-teal-50 p-3 text-xs font-semibold text-teal-900 dark:border-teal-900 dark:bg-teal-950/50 dark:text-teal-200">
              {msg}
            </div>
          )}

          {mode === "deposit" && (
            <div className="space-y-3 rounded-2xl border border-slate-200 bg-white p-4 shadow-sm dark:border-slate-800 dark:bg-slate-900">
              <h3 className="text-sm font-extrabold text-slate-900 dark:text-white">
                Telebirr Deposit
              </h3>
              <div className="flex items-center justify-between rounded-xl bg-slate-50 p-3 dark:bg-slate-800">
                <div>
                  <div className="text-[11px] text-slate-500">Send Telebirr to:</div>
                  <div className="text-sm font-extrabold text-slate-900 dark:text-white">
                    {wallet?.telebirr_merchant_phone} ({wallet?.telebirr_merchant_name})
                  </div>
                </div>
                <button
                  onClick={copyMerchant}
                  className="inline-flex items-center gap-1 rounded-lg bg-slate-200 px-2.5 py-1.5 text-xs font-bold text-slate-800 dark:bg-slate-700 dark:text-white"
                >
                  <Copy className="h-3.5 w-3.5" /> Copy
                </button>
              </div>
              <p className="text-[11px] text-slate-500 dark:text-slate-400">
                Payments from your verified number ({wallet?.masked_phone}) credit automatically in seconds! Paid from another phone? Enter your Telebirr Tx ID or upload a screenshot below.
              </p>

              <div className="grid grid-cols-2 gap-2">
                <input
                  value={txRef}
                  onChange={(e) => setTxRef(e.target.value)}
                  placeholder="Tx ID (e.g. DL241J0ZDQ)"
                  className="rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 text-xs font-semibold uppercase dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                />
                <input
                  value={expectedAmt}
                  onChange={(e) => setExpectedAmt(e.target.value)}
                  placeholder="Amount (Br, optional)"
                  type="number"
                  className="rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 text-xs font-semibold dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                />
              </div>

              <button
                onClick={submitTxClaim}
                disabled={busy || !txRef.trim()}
                className="w-full rounded-xl bg-teal-600 py-2 text-xs font-bold text-white disabled:opacity-50"
              >
                Verify Tx ID
              </button>

              <div className="border-t border-slate-200 pt-3 dark:border-slate-800">
                <label className="mb-1.5 block text-xs font-bold text-slate-600 dark:text-slate-300">
                  Or upload Telebirr screenshot:
                </label>
                <div className="flex items-center gap-2">
                  <input
                    type="file"
                    accept="image/*"
                    onChange={(e) => setScreenshot(e.target.files?.[0] || null)}
                    className="w-full text-xs text-slate-500 file:mr-2 file:rounded-lg file:border-0 file:bg-slate-100 file:px-3 file:py-1.5 file:font-bold dark:file:bg-slate-800 dark:file:text-white"
                  />
                  <button
                    onClick={submitScreenshot}
                    disabled={busy || !screenshot}
                    className="inline-flex shrink-0 items-center gap-1 rounded-xl bg-blue-600 px-3 py-2 text-xs font-bold text-white disabled:opacity-50"
                  >
                    <Upload className="h-3.5 w-3.5" /> Send
                  </button>
                </div>
              </div>
            </div>
          )}

          {mode === "withdraw" && (
            <div className="space-y-3 rounded-2xl border border-slate-200 bg-white p-4 shadow-sm dark:border-slate-800 dark:bg-slate-900">
              <h3 className="text-sm font-extrabold text-slate-900 dark:text-white">
                Withdraw to Telebirr ({wallet?.masked_phone})
              </h3>
              <p className="text-[11px] text-slate-500">
                Minimum withdrawal: {formatBr(wallet?.min_withdrawal_minor || 50000)}
              </p>
              <div className="flex gap-2">
                <input
                  value={withdrawAmt}
                  onChange={(e) => setWithdrawAmt(e.target.value)}
                  type="number"
                  placeholder="Amount in Br (e.g. 500)"
                  className="flex-1 rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 text-sm font-bold dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                />
                <button
                  onClick={submitWithdraw}
                  disabled={busy || !withdrawAmt.trim()}
                  className="rounded-xl bg-blue-600 px-4 py-2 text-xs font-bold text-white disabled:opacity-50"
                >
                  Request
                </button>
              </div>
            </div>
          )}
        </>
      ) : (
        <div className="space-y-2">
          {(wallet?.transactions || []).length === 0 ? (
            <div className="rounded-2xl border border-slate-200 bg-white p-6 text-center text-sm text-slate-500 dark:border-slate-800 dark:bg-slate-900">
              No wallet transactions yet.
            </div>
          ) : (
            wallet?.transactions.map((tx) => (
              <div
                key={tx.id}
                className="flex items-center justify-between rounded-2xl border border-slate-200 bg-white p-3 shadow-sm dark:border-slate-800 dark:bg-slate-900"
              >
                <div>
                  <div className="text-xs font-extrabold uppercase text-slate-800 dark:text-white">
                    {tx.tx_type.replace(/_/g, " ")}
                  </div>
                  <div className="text-[11px] text-slate-500">
                    {tx.note || tx.reference_code || "-"}
                  </div>
                </div>
                <div
                  className={`text-sm font-extrabold ${
                    tx.direction === "credit" || tx.direction === "unlock"
                      ? "text-emerald-600"
                      : "text-rose-600"
                  }`}
                >
                  {tx.direction === "credit" ? "+" : tx.direction === "debit" ? "-" : ""}
                  {formatBr(tx.amount_minor)}
                </div>
              </div>
            ))
          )}
        </div>
      )}
    </div>
  );
}
