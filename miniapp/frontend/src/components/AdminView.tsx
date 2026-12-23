import { useState } from "react";
import { Check, PhoneCall, Plus, RefreshCw, Trophy, Video, X } from "lucide-react";
import { apiFetch } from "../api";
import { formatBr } from "../i18n";
import type { AdminOverview } from "../types";

interface Props {
  overview: AdminOverview | null;
  onRefresh: () => void;
}

export function AdminView({ overview, onRefresh }: Props) {
  const [section, setSection] = useState<"rooms" | "phone" | "finance" | "draw">("rooms");
  const [msg, setMsg] = useState<string | null>(null);

  // Create room form
  const [title, setTitle] = useState("");
  const [categoryTag, setCategoryTag] = useState("Zema");
  const [capacity, setCapacity] = useState("50");
  const [stakeEtb, setStakeEtb] = useState("10");
  const [prize1, setPrize1] = useState("250");
  const [prize2, setPrize2] = useState("150");
  const [maxPicks, setMaxPicks] = useState("3");
  const [durationMin, setDurationMin] = useState("30");
  const [openNow, setOpenNow] = useState(true);

  // Phone reservation form
  const [resRoomId, setResRoomId] = useState("");
  const [resNumbers, setResNumbers] = useState("");
  const [resBuyerName, setResBuyerName] = useState("");
  const [resBuyerPhone, setResBuyerPhone] = useState("");
  const [resAccepted, setResAccepted] = useState(false);

  // Draw & Video form
  const [drawRoomId, setDrawRoomId] = useState("");
  const [winRank1, setWinRank1] = useState("");
  const [winRank2, setWinRank2] = useState("");
  const [videoUrl, setVideoUrl] = useState("");
  const [videoFile, setVideoFile] = useState<File | null>(null);

  // Manual deposit approval inputs
  const [depAmts, setDepAmts] = useState<Record<number, string>>({});

  const runAction = async (fn: () => Promise<void>) => {
    setMsg(null);
    try {
      await fn();
      onRefresh();
    } catch (err) {
      setMsg(err instanceof Error ? err.message : "Action failed");
    }
  };

  const handleCreateRoom = () =>
    runAction(async () => {
      const tiers = [{ rank: 1, amount_etb: prize1 }];
      if (prize2.trim() && Number(prize2) > 0) {
        tiers.push({ rank: 2, amount_etb: prize2 });
      }
      await apiFetch("/api/admin/rooms", {
        method: "POST",
        body: JSON.stringify({
          title,
          category_tag: categoryTag,
          capacity: Number(capacity),
          stake_etb: stakeEtb,
          prize_tiers: tiers,
          max_picks_per_user: maxPicks.trim() ? Number(maxPicks) : null,
          duration_minutes: durationMin.trim() ? Number(durationMin) : null,
          open_immediately: openNow,
        }),
      });
      setTitle("");
      setMsg("Room created!");
    });

  const handleCreatePhoneRes = () =>
    runAction(async () => {
      const roomId = Number(resRoomId || overview?.rooms[0]?.id);
      const nums = resNumbers
        .split(",")
        .map((s) => Number(s.trim()))
        .filter((n) => n > 0);
      await apiFetch(`/api/admin/rooms/${roomId}/phone-reservations`, {
        method: "POST",
        body: JSON.stringify({
          numbers: nums,
          buyer_name: resBuyerName,
          buyer_phone: resBuyerPhone || null,
          payment_accepted: resAccepted,
        }),
      });
      setResNumbers("");
      setResBuyerName("");
      setResBuyerPhone("");
      setMsg(
        resAccepted
          ? "Phone reservation saved & tickets issued."
          : "10-minute hold created! Accept or re-verify before timer ends."
      );
    });

  const handleDrawSubmit = () =>
    runAction(async () => {
      const roomId = Number(drawRoomId || overview?.rooms[0]?.id);
      const assignments = [{ rank: 1, ticket_number: Number(winRank1) }];
      if (winRank2.trim()) {
        assignments.push({ rank: 2, ticket_number: Number(winRank2) });
      }
      await apiFetch(`/api/admin/rooms/${roomId}/draw`, {
        method: "POST",
        body: JSON.stringify({
          winning_assignments: assignments,
          video_url: videoUrl.trim() || null,
        }),
      });
      if (videoFile) {
        const fd = new FormData();
        fd.append("file", videoFile);
        await apiFetch(`/api/admin/rooms/${roomId}/video-upload`, {
          method: "POST",
          body: fd,
        });
      }
      setWinRank1("");
      setWinRank2("");
      setVideoUrl("");
      setVideoFile(null);
      setMsg("Draw published and winners credited/flagged!");
    });

  return (
    <div className="space-y-4 pb-24">
      <div className="flex items-center justify-between rounded-2xl bg-slate-900 p-4 text-white">
        <div>
          <h2 className="text-base font-extrabold">Admin Control Center</h2>
          <p className="text-xs text-slate-300">Rooms, Phone Holds, Draws & Wallet</p>
        </div>
        <button
          onClick={onRefresh}
          className="inline-flex items-center gap-1 rounded-full bg-white/15 px-3 py-1.5 text-xs font-bold"
        >
          <RefreshCw className="h-3.5 w-3.5" /> Refresh
        </button>
      </div>

      <div className="grid grid-cols-4 gap-1.5 rounded-xl bg-slate-200 p-1 text-xs font-bold dark:bg-slate-800">
        {(["rooms", "phone", "draw", "finance"] as const).map((k) => (
          <button
            key={k}
            onClick={() => setSection(k)}
            className={`rounded-lg py-2 capitalize ${
              section === k
                ? "bg-white text-slate-900 shadow dark:bg-slate-900 dark:text-white"
                : "text-slate-600 dark:text-slate-300"
            }`}
          >
            {k}
          </button>
        ))}
      </div>

      {msg && (
        <div className="rounded-xl border border-teal-200 bg-teal-50 p-3 text-xs font-semibold text-teal-900 dark:border-teal-800 dark:bg-teal-950/50 dark:text-teal-200">
          {msg}
        </div>
      )}

      {section === "rooms" && (
        <div className="space-y-4">
          <div className="space-y-2.5 rounded-2xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900">
            <h3 className="flex items-center gap-1.5 text-sm font-extrabold">
              <Plus className="h-4 w-4 text-emerald-600" /> Create Room / Round
            </h3>
            <div className="grid grid-cols-2 gap-2 text-xs">
              <input
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                placeholder="Room title (e.g. Quick 50 Jar)"
                className="col-span-2 rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 dark:border-slate-700 dark:bg-slate-800"
              />
              <input
                value={categoryTag}
                onChange={(e) => setCategoryTag(e.target.value)}
                placeholder="Tag (Zema / Lalibela)"
                className="rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 dark:border-slate-700 dark:bg-slate-800"
              />
              <input
                value={capacity}
                onChange={(e) => setCapacity(e.target.value)}
                placeholder="Capacity (50)"
                type="number"
                className="rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 dark:border-slate-700 dark:bg-slate-800"
              />
              <input
                value={stakeEtb}
                onChange={(e) => setStakeEtb(e.target.value)}
                placeholder="Stake Br (10)"
                type="number"
                className="rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 dark:border-slate-700 dark:bg-slate-800"
              />
              <input
                value={durationMin}
                onChange={(e) => setDurationMin(e.target.value)}
                placeholder="Timer min (30)"
                type="number"
                className="rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 dark:border-slate-700 dark:bg-slate-800"
              />
              <input
                value={prize1}
                onChange={(e) => setPrize1(e.target.value)}
                placeholder="1st Prize Br (250)"
                type="number"
                className="rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 dark:border-slate-700 dark:bg-slate-800"
              />
              <input
                value={prize2}
                onChange={(e) => setPrize2(e.target.value)}
                placeholder="2nd Prize Br (optional)"
                type="number"
                className="rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 dark:border-slate-700 dark:bg-slate-800"
              />
              <input
                value={maxPicks}
                onChange={(e) => setMaxPicks(e.target.value)}
                placeholder="Max picks/user (3)"
                type="number"
                className="rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 dark:border-slate-700 dark:bg-slate-800"
              />
              <label className="flex items-center gap-2 px-1 font-semibold">
                <input
                  type="checkbox"
                  checked={openNow}
                  onChange={(e) => setOpenNow(e.target.checked)}
                />
                Open immediately
              </label>
            </div>
            <button
              onClick={handleCreateRoom}
              disabled={!title.trim()}
              className="w-full rounded-xl bg-emerald-600 py-2.5 text-xs font-bold text-white disabled:opacity-50"
            >
              Create Room
            </button>
          </div>

          <div className="space-y-2">
            {(overview?.rooms || []).map((r) => (
              <div
                key={r.id}
                className="flex items-center justify-between rounded-2xl border border-slate-200 bg-white p-3 text-xs dark:border-slate-800 dark:bg-slate-900"
              >
                <div>
                  <div className="font-extrabold">
                    #{r.id} {r.title} ({r.status.toUpperCase()})
                  </div>
                  <div className="text-slate-500">
                    {r.tickets_sold}/{r.capacity} sold • Stake {formatBr(r.stake_minor)}
                  </div>
                </div>
                <div className="flex gap-1.5">
                  {r.status !== "open" && r.status !== "drawn" && (
                    <button
                      onClick={() =>
                        runAction(async () => {
                          await apiFetch(`/api/admin/rooms/${r.id}/open`, {
                            method: "POST",
                            body: JSON.stringify({}),
                          });
                        })
                      }
                      className="rounded-lg bg-emerald-600 px-2.5 py-1 font-bold text-white"
                    >
                      Open
                    </button>
                  )}
                  {r.status === "open" && (
                    <button
                      onClick={() =>
                        runAction(async () => {
                          await apiFetch(`/api/admin/rooms/${r.id}/close`, {
                            method: "POST",
                          });
                        })
                      }
                      className="rounded-lg bg-amber-600 px-2.5 py-1 font-bold text-white"
                    >
                      Close
                    </button>
                  )}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {section === "phone" && (
        <div className="space-y-4">
          <div className="space-y-2.5 rounded-2xl border border-slate-200 bg-white p-4 text-xs dark:border-slate-800 dark:bg-slate-900">
            <h3 className="flex items-center gap-1.5 text-sm font-extrabold">
              <PhoneCall className="h-4 w-4 text-blue-600" /> Reserve Numbers for Phone Buyer
            </h3>
            <select
              value={resRoomId || overview?.rooms[0]?.id || ""}
              onChange={(e) => setResRoomId(e.target.value)}
              className="w-full rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 dark:border-slate-700 dark:bg-slate-800"
            >
              {(overview?.rooms || [])
                .filter((r) => r.status === "open")
                .map((r) => (
                  <option key={r.id} value={r.id}>
                    #{r.id} {r.title}
                  </option>
                ))}
            </select>
            <input
              value={resNumbers}
              onChange={(e) => setResNumbers(e.target.value)}
              placeholder="Numbers (comma separated, e.g. 7, 12)"
              className="w-full rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 dark:border-slate-700 dark:bg-slate-800"
            />
            <div className="grid grid-cols-2 gap-2">
              <input
                value={resBuyerName}
                onChange={(e) => setResBuyerName(e.target.value)}
                placeholder="Buyer name"
                className="rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 dark:border-slate-700 dark:bg-slate-800"
              />
              <input
                value={resBuyerPhone}
                onChange={(e) => setResBuyerPhone(e.target.value)}
                placeholder="Buyer phone (optional)"
                className="rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 dark:border-slate-700 dark:bg-slate-800"
              />
            </div>
            <label className="flex items-center gap-2 font-bold">
              <input
                type="checkbox"
                checked={resAccepted}
                onChange={(e) => setResAccepted(e.target.checked)}
              />
              Payment Accepted (unchecked = 10-min temporary hold)
            </label>
            <button
              onClick={handleCreatePhoneRes}
              disabled={!resNumbers.trim() || !resBuyerName.trim()}
              className="w-full rounded-xl bg-blue-600 py-2.5 font-bold text-white disabled:opacity-50"
            >
              Reserve Numbers
            </button>
          </div>

          <div className="space-y-2">
            {(overview?.phone_reservations || []).map((pr) => (
              <div
                key={pr.id}
                className="rounded-2xl border border-slate-200 bg-white p-3 text-xs dark:border-slate-800 dark:bg-slate-900"
              >
                <div className="flex items-center justify-between">
                  <div>
                    <div className="font-extrabold">
                      {pr.buyer_name} ({pr.buyer_phone || "no phone"}) — #{pr.numbers.join(", #")}
                    </div>
                    <div className="text-slate-500">
                      {pr.room_title} • {pr.status}
                      {pr.seconds_remaining !== null ? ` • ${Math.ceil(pr.seconds_remaining / 60)}m left` : ""}
                    </div>
                  </div>
                </div>
                {pr.status === "pending_payment" && (
                  <div className="mt-2 flex gap-1.5">
                    <button
                      onClick={() =>
                        runAction(() =>
                          apiFetch(`/api/admin/phone-reservations/${pr.id}/accept`, {
                            method: "POST",
                          }).then(() => undefined)
                        )
                      }
                      className="rounded-lg bg-emerald-600 px-2.5 py-1 font-bold text-white"
                    >
                      Accept Payment
                    </button>
                    <button
                      onClick={() =>
                        runAction(() =>
                          apiFetch(`/api/admin/phone-reservations/${pr.id}/reverify`, {
                            method: "POST",
                          }).then(() => undefined)
                        )
                      }
                      className="rounded-lg bg-blue-600 px-2.5 py-1 font-bold text-white"
                    >
                      Re-verify (+10m)
                    </button>
                    <button
                      onClick={() =>
                        runAction(() =>
                          apiFetch(`/api/admin/phone-reservations/${pr.id}/release`, {
                            method: "POST",
                          }).then(() => undefined)
                        )
                      }
                      className="rounded-lg bg-rose-600 px-2.5 py-1 font-bold text-white"
                    >
                      Release
                    </button>
                  </div>
                )}
              </div>
            ))}
          </div>
        </div>
      )}

      {section === "draw" && (
        <div className="space-y-4">
          <div className="space-y-2.5 rounded-2xl border border-slate-200 bg-white p-4 text-xs dark:border-slate-800 dark:bg-slate-900">
            <h3 className="flex items-center gap-1.5 text-sm font-extrabold">
              <Trophy className="h-4 w-4 text-amber-500" /> Enter Winning Numbers & Draw Video
            </h3>
            <select
              value={drawRoomId || overview?.rooms[0]?.id || ""}
              onChange={(e) => setDrawRoomId(e.target.value)}
              className="w-full rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 dark:border-slate-700 dark:bg-slate-800"
            >
              {(overview?.rooms || [])
                .filter((r) => r.status !== "drawn")
                .map((r) => (
                  <option key={r.id} value={r.id}>
                    #{r.id} {r.title} ({r.tickets_sold} sold)
                  </option>
                ))}
            </select>
            <div className="grid grid-cols-2 gap-2">
              <input
                value={winRank1}
                onChange={(e) => setWinRank1(e.target.value)}
                placeholder="Rank #1 Ticket #"
                type="number"
                className="rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 dark:border-slate-700 dark:bg-slate-800"
              />
              <input
                value={winRank2}
                onChange={(e) => setWinRank2(e.target.value)}
                placeholder="Rank #2 Ticket # (if 2 winners)"
                type="number"
                className="rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 dark:border-slate-700 dark:bg-slate-800"
              />
            </div>
            <input
              value={videoUrl}
              onChange={(e) => setVideoUrl(e.target.value)}
              placeholder="YouTube or Video URL (optional)"
              className="w-full rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 dark:border-slate-700 dark:bg-slate-800"
            />
            <div className="flex items-center gap-2">
              <Video className="h-4 w-4 text-teal-600" />
              <input
                type="file"
                accept="video/*"
                onChange={(e) => setVideoFile(e.target.files?.[0] || null)}
                className="w-full text-xs"
              />
            </div>
            <button
              onClick={handleDrawSubmit}
              disabled={!winRank1.trim()}
              className="w-full rounded-xl bg-gradient-to-r from-amber-500 to-orange-600 py-2.5 font-bold text-white disabled:opacity-50"
            >
              Publish Winning Number(s)
            </button>
          </div>

          {(overview?.offline_payouts || []).length > 0 && (
            <div className="space-y-2">
              <h4 className="text-xs font-extrabold text-amber-600">
                Offline Phone Winners (Payout Needed)
              </h4>
              {overview?.offline_payouts.map((op) => (
                <div
                  key={op.ticket_id}
                  className="flex items-center justify-between rounded-2xl border border-amber-300 bg-amber-50 p-3 text-xs dark:border-amber-800 dark:bg-amber-950/40"
                >
                  <div>
                    <div className="font-extrabold">
                      {op.buyer_name} ({op.buyer_phone || "no phone"}) — Ticket #{op.ticket_number}
                    </div>
                    <div>
                      {op.room_title} Rank #{op.win_rank} • {formatBr(op.prize_won_minor)}
                    </div>
                  </div>
                  <button
                    onClick={() =>
                      runAction(() =>
                        apiFetch(`/api/admin/tickets/${op.ticket_id}/mark-offline-paid`, {
                          method: "POST",
                        }).then(() => undefined)
                      )
                    }
                    className="rounded-lg bg-emerald-600 px-3 py-1.5 font-bold text-white"
                  >
                    Mark Paid
                  </button>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {section === "finance" && (
        <div className="space-y-4 text-xs">
          <div className="space-y-2">
            <h4 className="font-extrabold">Pending Deposits</h4>
            {(overview?.pending_deposits || []).map((d) => (
              <div
                key={d.id}
                className="rounded-2xl border border-slate-200 bg-white p-3 dark:border-slate-800 dark:bg-slate-900"
              >
                <div className="font-extrabold">
                  {d.deposit_code} • @{d.username || "user"} ({d.user_phone || "-"})
                </div>
                <div className="text-slate-500">
                  Method: {d.method} • Tx: {d.claimed_tx_ref || "-"} • Expected:{" "}
                  {d.expected_amount_minor ? formatBr(d.expected_amount_minor) : "-"}
                </div>
                <div className="mt-2 flex items-center gap-2">
                  <input
                    value={
                      depAmts[d.id] ??
                      (d.expected_amount_minor ? String(d.expected_amount_minor / 100) : "")
                    }
                    onChange={(e) => setDepAmts({ ...depAmts, [d.id]: e.target.value })}
                    placeholder="Amount Br"
                    type="number"
                    className="w-28 rounded-lg border border-slate-200 bg-slate-50 px-2 py-1 dark:border-slate-700 dark:bg-slate-800"
                  />
                  <button
                    onClick={() =>
                      runAction(() =>
                        apiFetch(`/api/admin/deposits/${d.id}/approve`, {
                          method: "POST",
                          body: JSON.stringify({
                            amount_etb:
                              depAmts[d.id] ||
                              String((d.expected_amount_minor || 0) / 100),
                          }),
                        }).then(() => undefined)
                      )
                    }
                    className="inline-flex items-center gap-1 rounded-lg bg-emerald-600 px-2.5 py-1 font-bold text-white"
                  >
                    <Check className="h-3.5 w-3.5" /> Approve
                  </button>
                  <button
                    onClick={() =>
                      runAction(() =>
                        apiFetch(`/api/admin/deposits/${d.id}/reject`, {
                          method: "POST",
                          body: JSON.stringify({}),
                        }).then(() => undefined)
                      )
                    }
                    className="inline-flex items-center gap-1 rounded-lg bg-rose-600 px-2.5 py-1 font-bold text-white"
                  >
                    <X className="h-3.5 w-3.5" /> Reject
                  </button>
                </div>
              </div>
            ))}
          </div>

          <div className="space-y-2">
            <h4 className="font-extrabold">Pending Withdrawals</h4>
            {(overview?.pending_withdrawals || []).map((w) => (
              <div
                key={w.id}
                className="flex items-center justify-between rounded-2xl border border-slate-200 bg-white p-3 dark:border-slate-800 dark:bg-slate-900"
              >
                <div>
                  <div className="font-extrabold">
                    {w.withdrawal_code} • {formatBr(w.amount_minor)}
                  </div>
                  <div className="text-slate-500">
                    To {w.destination_phone} (@{w.username || "user"})
                  </div>
                </div>
                <div className="flex gap-1.5">
                  <button
                    onClick={() =>
                      runAction(() =>
                        apiFetch(`/api/admin/withdrawals/${w.id}/approve`, {
                          method: "POST",
                          body: JSON.stringify({}),
                        }).then(() => undefined)
                      )
                    }
                    className="rounded-lg bg-emerald-600 px-2.5 py-1 font-bold text-white"
                  >
                    Paid
                  </button>
                  <button
                    onClick={() =>
                      runAction(() =>
                        apiFetch(`/api/admin/withdrawals/${w.id}/reject`, {
                          method: "POST",
                          body: JSON.stringify({}),
                        }).then(() => undefined)
                      )
                    }
                    className="rounded-lg bg-rose-600 px-2.5 py-1 font-bold text-white"
                  >
                    Reject
                  </button>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
