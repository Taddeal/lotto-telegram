import { useEffect, useState } from "react";
import { Check, Eye, PhoneCall, Plus, RefreshCw, Trophy, Video, X } from "lucide-react";
import { apiFetch, apiFetchBlob } from "../api";
import { formatBr } from "../i18n";
import type { AdminOverview } from "../types";

interface Props {
  overview: AdminOverview | null;
  onRefresh: () => void;
}

export function AdminView({ overview, onRefresh }: Props) {
  const [section, setSection] = useState<"rooms" | "phone" | "finance" | "draw">("rooms");
  const [msg, setMsg] = useState<string | null>(null);

  // Create room form (all 4 ticket metrics must be explicitly entered; close mode defaults to manual)
  const [title, setTitle] = useState("");
  const [categoryTag, setCategoryTag] = useState("Zema");
  const [capacity, setCapacity] = useState("");
  const [stakeEtb, setStakeEtb] = useState("");
  const [maxPicks, setMaxPicks] = useState("");
  const [totalPrizeEtb, setTotalPrizeEtb] = useState("");
  const [splitWinners, setSplitWinners] = useState(false);
  const [tierAmts, setTierAmts] = useState<string[]>(["", ""]);
  const [closeMode, setCloseMode] = useState<"manual" | "timer">("manual");
  const [durationMin, setDurationMin] = useState("");
  const [openNow, setOpenNow] = useState(true);

  // Per-room reopen minutes overrides
  const [reopenMins, setReopenMins] = useState<Record<number, string>>({});

  // Phone reservation form
  const [resRoomId, setResRoomId] = useState("");
  const [resNumbers, setResNumbers] = useState("");
  const [resBuyerName, setResBuyerName] = useState("");
  const [resBuyerPhone, setResBuyerPhone] = useState("");
  const [resAccepted, setResAccepted] = useState(false);

  // Draw & Video form
  const [drawRoomId, setDrawRoomId] = useState("");
  const [winNumbers, setWinNumbers] = useState<Record<number, string>>({});
  const [videoUrl, setVideoUrl] = useState("");
  const [videoFile, setVideoFile] = useState<File | null>(null);

  // Manual deposit approval & screenshot preview
  const [depAmts, setDepAmts] = useState<Record<number, string>>({});
  const [previewDep, setPreviewDep] = useState<AdminOverview["pending_deposits"][number] | null>(null);
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);

  useEffect(() => {
    return () => {
      if (previewUrl) URL.revokeObjectURL(previewUrl);
    };
  }, [previewUrl]);

  const closePreview = () => {
    if (previewUrl) URL.revokeObjectURL(previewUrl);
    setPreviewUrl(null);
    setPreviewDep(null);
  };

  const openScreenshotPreview = async (dep: AdminOverview["pending_deposits"][number]) => {
    setMsg(null);
    if (previewUrl) URL.revokeObjectURL(previewUrl);
    setPreviewUrl(null);
    setPreviewDep(dep);
    setPreviewLoading(true);
    try {
      const blob = await apiFetchBlob(`/api/admin/deposits/${dep.id}/screenshot`);
      const objUrl = URL.createObjectURL(blob);
      setPreviewUrl(objUrl);
    } catch (err) {
      setPreviewDep(null);
      setMsg(err instanceof Error ? err.message : "Failed to load screenshot");
    } finally {
      setPreviewLoading(false);
    }
  };

  const runAction = async (fn: () => Promise<void>) => {
    setMsg(null);
    try {
      await fn();
      onRefresh();
    } catch (err) {
      setMsg(err instanceof Error ? err.message : "Action failed");
    }
  };

  const openRooms = (overview?.rooms || []).filter((r) => r.status === "open");
  const undrawnRooms = (overview?.rooms || []).filter((r) => r.status !== "drawn");
  const effectiveResRoomId = openRooms.some((r) => String(r.id) === resRoomId)
    ? resRoomId
    : String(openRooms[0]?.id || "");
  const effectiveDrawRoomId = undrawnRooms.some((r) => String(r.id) === drawRoomId)
    ? drawRoomId
    : String(undrawnRooms[0]?.id || "");
  const selectedDrawRoom =
    undrawnRooms.find((r) => String(r.id) === effectiveDrawRoomId) || null;

  const capNum = Number(capacity);
  const stakeNum = Number(stakeEtb);
  const maxPickNum = Number(maxPicks);
  const totalPrizeNum = Number(totalPrizeEtb);
  const durationNum = Number(durationMin);

  const tierSum = tierAmts.reduce((acc, v) => acc + (Number(v) || 0), 0);
  const splitValid =
    !splitWinners ||
    (tierAmts.length >= 2 &&
      tierAmts.every((v) => v.trim() !== "" && Number(v) > 0) &&
      Math.round(tierSum * 100) === Math.round(totalPrizeNum * 100));

  const createFormError = (() => {
    if (!title.trim()) return null;
    if (!capacity.trim() || !Number.isInteger(capNum) || capNum < 1) {
      return "Enter Available Numbers (>= 1).";
    }
    if (!stakeEtb.trim() || isNaN(stakeNum) || stakeNum <= 0) {
      return "Enter Ticket Price (> 0 Br).";
    }
    if (!maxPicks.trim() || !Number.isInteger(maxPickNum) || maxPickNum < 1) {
      return "Enter Maximum Pick per user (>= 1).";
    }
    if (maxPickNum > capNum) {
      return `Maximum Pick (${maxPickNum}) cannot exceed Available Numbers (${capNum}).`;
    }
    if (!totalPrizeEtb.trim() || isNaN(totalPrizeNum) || totalPrizeNum <= 0) {
      return "Enter Total Prize (> 0 Br).";
    }
    if (splitWinners && !splitValid) {
      return `Winner rank prizes (${tierSum} Br) must equal Total Prize (${totalPrizeNum} Br).`;
    }
    if (closeMode === "timer" && (!durationMin.trim() || !Number.isInteger(durationNum) || durationNum < 1)) {
      return "Enter Selection Time in minutes (>= 1) for Timed mode.";
    }
    return null;
  })();

  const canCreateRoom =
    Boolean(title.trim()) &&
    capacity.trim() !== "" &&
    stakeEtb.trim() !== "" &&
    maxPicks.trim() !== "" &&
    totalPrizeEtb.trim() !== "" &&
    (closeMode === "manual" || durationMin.trim() !== "") &&
    createFormError === null;

  const handleCreateRoom = () =>
    runAction(async () => {
      if (!canCreateRoom) {
        throw new Error(createFormError || "Please fill in all required ticket settings.");
      }
      const tiersPayload = splitWinners
        ? tierAmts.map((amt, idx) => ({ rank: idx + 1, amount_etb: amt.trim() }))
        : undefined;
      await apiFetch("/api/admin/rooms", {
        method: "POST",
        body: JSON.stringify({
          title: title.trim(),
          category_tag: categoryTag.trim() || "Zema",
          capacity: capNum,
          stake_etb: stakeEtb.trim(),
          total_prize_etb: totalPrizeEtb.trim(),
          ...(tiersPayload ? { prize_tiers: tiersPayload } : {}),
          max_picks_per_user: maxPickNum,
          close_mode: closeMode,
          duration_minutes: closeMode === "timer" ? durationNum : null,
          open_immediately: openNow,
        }),
      });
      setTitle("");
      setCapacity("");
      setStakeEtb("");
      setMaxPicks("");
      setTotalPrizeEtb("");
      setSplitWinners(false);
      setTierAmts(["", ""]);
      setCloseMode("manual");
      setDurationMin("");
      setMsg("Room created!");
    });

  const handleCreatePhoneRes = () =>
    runAction(async () => {
      const roomId = Number(effectiveResRoomId);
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
      if (!selectedDrawRoom) {
        throw new Error("Select an undrawn room first.");
      }
      const assignments = selectedDrawRoom.prize_tiers.map((tier) => ({
        rank: tier.rank,
        ticket_number: Number(winNumbers[tier.rank]),
      }));
      await apiFetch(`/api/admin/rooms/${selectedDrawRoom.id}/draw`, {
        method: "POST",
        body: JSON.stringify({
          winning_assignments: assignments,
          video_url: videoUrl.trim() || null,
        }),
      });
      if (videoFile) {
        const fd = new FormData();
        fd.append("file", videoFile);
        await apiFetch(`/api/admin/rooms/${selectedDrawRoom.id}/video-upload`, {
          method: "POST",
          body: fd,
        });
      }
      setWinNumbers({});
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
          <div className="space-y-3 rounded-2xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900">
            <h3 className="flex items-center gap-1.5 text-sm font-extrabold">
              <Plus className="h-4 w-4 text-emerald-600" /> Create Room / Ticket
            </h3>

            <div className="grid grid-cols-2 gap-2.5 text-xs">
              <label className="col-span-2 block">
                <span className="mb-1 block text-[11px] font-bold text-slate-600 dark:text-slate-300">
                  Room / Ticket Title *
                </span>
                <input
                  value={title}
                  onChange={(e) => setTitle(e.target.value)}
                  placeholder="e.g. Quick 50 Jar"
                  className="w-full rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 dark:border-slate-700 dark:bg-slate-800"
                />
              </label>

              <label className="block">
                <span className="mb-1 block text-[11px] font-bold text-slate-600 dark:text-slate-300">
                  Category Tag
                </span>
                <input
                  value={categoryTag}
                  onChange={(e) => setCategoryTag(e.target.value)}
                  placeholder="Zema / Lalibela"
                  className="w-full rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 dark:border-slate-700 dark:bg-slate-800"
                />
              </label>

              <label className="block">
                <span className="mb-1 block text-[11px] font-bold text-slate-600 dark:text-slate-300">
                  Available Numbers (1–N) *
                </span>
                <input
                  value={capacity}
                  onChange={(e) => setCapacity(e.target.value)}
                  placeholder="e.g. 50"
                  type="number"
                  min={1}
                  className="w-full rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 dark:border-slate-700 dark:bg-slate-800"
                />
              </label>

              <label className="block">
                <span className="mb-1 block text-[11px] font-bold text-slate-600 dark:text-slate-300">
                  Ticket Price (Br) *
                </span>
                <input
                  value={stakeEtb}
                  onChange={(e) => setStakeEtb(e.target.value)}
                  placeholder="e.g. 20"
                  type="number"
                  min={1}
                  className="w-full rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 dark:border-slate-700 dark:bg-slate-800"
                />
              </label>

              <label className="block">
                <span className="mb-1 block text-[11px] font-bold text-slate-600 dark:text-slate-300">
                  Maximum Pick / User *
                </span>
                <input
                  value={maxPicks}
                  onChange={(e) => setMaxPicks(e.target.value)}
                  placeholder="e.g. 3"
                  type="number"
                  min={1}
                  className="w-full rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 dark:border-slate-700 dark:bg-slate-800"
                />
              </label>

              <label className="col-span-2 block">
                <span className="mb-1 block text-[11px] font-bold text-slate-600 dark:text-slate-300">
                  Total Prize (Br) *
                </span>
                <input
                  value={totalPrizeEtb}
                  onChange={(e) => setTotalPrizeEtb(e.target.value)}
                  placeholder="e.g. 500"
                  type="number"
                  min={1}
                  className="w-full rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 dark:border-slate-700 dark:bg-slate-800"
                />
              </label>

              <div className="col-span-2 rounded-xl border border-slate-200 bg-slate-50 p-2.5 dark:border-slate-700 dark:bg-slate-800/60">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[11px] font-bold text-slate-700 dark:text-slate-200">
                    {splitWinners
                      ? `Multi-Winner Split (${tierSum} / ${totalPrizeNum || 0} Br)`
                      : `Winner Payout: 1 Winner gets ${totalPrizeEtb ? `${totalPrizeEtb} Br` : "Total Prize"}`}
                  </span>
                  <button
                    type="button"
                    onClick={() => setSplitWinners((v) => !v)}
                    className="rounded-lg bg-slate-200 px-2 py-1 text-[10px] font-bold text-slate-800 dark:bg-slate-700 dark:text-slate-100"
                  >
                    {splitWinners ? "Use 1 Winner" : "+ Split Winners"}
                  </button>
                </div>

                {splitWinners && (
                  <div className="mt-2 space-y-1.5">
                    <div className="grid grid-cols-2 gap-2">
                      {tierAmts.map((amt, idx) => (
                        <div key={idx} className="flex items-center gap-1">
                          <span className="w-12 shrink-0 text-[11px] font-bold text-slate-500">
                            Rank #{idx + 1}
                          </span>
                          <input
                            value={amt}
                            onChange={(e) =>
                              setTierAmts((prev) =>
                                prev.map((v, i) => (i === idx ? e.target.value : v))
                              )
                            }
                            placeholder="Br"
                            type="number"
                            min={1}
                            className="w-full rounded-lg border border-slate-200 bg-white px-2 py-1.5 dark:border-slate-600 dark:bg-slate-900"
                          />
                        </div>
                      ))}
                    </div>
                    <div className="flex gap-2">
                      <button
                        type="button"
                        onClick={() => setTierAmts((prev) => [...prev, ""])}
                        className="rounded-md bg-emerald-100 px-2 py-0.5 text-[10px] font-bold text-emerald-800 dark:bg-emerald-950 dark:text-emerald-200"
                      >
                        + Add Rank
                      </button>
                      {tierAmts.length > 2 && (
                        <button
                          type="button"
                          onClick={() => setTierAmts((prev) => prev.slice(0, -1))}
                          className="rounded-md bg-rose-100 px-2 py-0.5 text-[10px] font-bold text-rose-800 dark:bg-rose-950 dark:text-rose-200"
                        >
                          - Remove Rank
                        </button>
                      )}
                    </div>
                  </div>
                )}
              </div>

              <div className="col-span-2 rounded-xl border border-slate-200 bg-slate-50 p-2.5 dark:border-slate-700 dark:bg-slate-800/60">
                <span className="mb-1.5 block text-[11px] font-bold text-slate-700 dark:text-slate-200">
                  Selection Close Mode
                </span>
                <div className="grid grid-cols-2 gap-1.5">
                  <button
                    type="button"
                    onClick={() => {
                      setCloseMode("manual");
                      setDurationMin("");
                    }}
                    className={`rounded-lg py-1.5 text-[11px] font-bold ${
                      closeMode === "manual"
                        ? "bg-slate-900 text-white dark:bg-emerald-600"
                        : "bg-white text-slate-600 dark:bg-slate-900 dark:text-slate-300"
                    }`}
                  >
                    Manual (Default)
                  </button>
                  <button
                    type="button"
                    onClick={() => setCloseMode("timer")}
                    className={`rounded-lg py-1.5 text-[11px] font-bold ${
                      closeMode === "timer"
                        ? "bg-slate-900 text-white dark:bg-emerald-600"
                        : "bg-white text-slate-600 dark:bg-slate-900 dark:text-slate-300"
                    }`}
                  >
                    Timed (Minutes)
                  </button>
                </div>
                {closeMode === "manual" ? (
                  <p className="mt-1.5 text-[10px] text-slate-500 dark:text-slate-400">
                    Stays open until you click Close manually (or all numbers sell out).
                  </p>
                ) : (
                  <div className="mt-2 space-y-1">
                    <input
                      value={durationMin}
                      onChange={(e) => setDurationMin(e.target.value)}
                      placeholder="Selection time in minutes (e.g. 30) *"
                      type="number"
                      min={1}
                      className="w-full rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 dark:border-slate-600 dark:bg-slate-900"
                    />
                    <p className="text-[10px] text-slate-500 dark:text-slate-400">
                      When countdown hits 00:00, selection auto-closes for draw (you can still Re-open if needed).
                    </p>
                  </div>
                )}
              </div>

              <label className="col-span-2 flex items-center gap-2 px-1 font-semibold">
                <input
                  type="checkbox"
                  checked={openNow}
                  onChange={(e) => setOpenNow(e.target.checked)}
                />
                Open immediately for players (uncheck to save as Draft)
              </label>
            </div>

            {capNum > 0 && stakeNum > 0 && (
              <div className="rounded-xl bg-emerald-50 px-3 py-2 text-[11px] font-semibold text-emerald-900 dark:bg-emerald-950/40 dark:text-emerald-200">
                Summary: 1–{capNum} numbers • {stakeNum} Br/ticket • Max Pot{" "}
                {(capNum * stakeNum).toLocaleString()} Br
                {totalPrizeNum > 0 ? ` • Total Prize ${totalPrizeNum.toLocaleString()} Br` : ""}
              </div>
            )}

            {createFormError && (
              <div className="rounded-xl bg-rose-50 px-3 py-2 text-[11px] font-semibold text-rose-700 dark:bg-rose-950/40 dark:text-rose-200">
                {createFormError}
              </div>
            )}

            <button
              onClick={handleCreateRoom}
              disabled={!canCreateRoom}
              className="w-full rounded-xl bg-emerald-600 py-2.5 text-xs font-bold text-white disabled:opacity-50"
            >
              Create Room
            </button>
          </div>

          <div className="space-y-2">
            {(overview?.rooms || []).map((r) => (
              <div
                key={r.id}
                className="space-y-2 rounded-2xl border border-slate-200 bg-white p-3 text-xs dark:border-slate-800 dark:bg-slate-900"
              >
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <div className="font-extrabold">
                      #{r.id} {r.title} ({r.status.toUpperCase()})
                    </div>
                    <div className="text-slate-500">
                      1–{r.capacity} ({r.tickets_sold}/{r.capacity} sold) • Price{" "}
                      {formatBr(r.stake_minor)} • Prize {formatBr(r.total_prize_minor)}
                    </div>
                    <div className="text-[11px] text-slate-400">
                      Max pick: {r.max_picks_per_user ?? "∞"} •{" "}
                      {r.close_mode === "manual"
                        ? "Manual close"
                        : `Timer ${r.duration_minutes ?? 0}m`}
                    </div>
                  </div>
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

                {r.status !== "open" && r.status !== "drawn" && (
                  <div className="flex flex-wrap items-center gap-1.5 pt-1">
                    <button
                      onClick={() =>
                        runAction(async () => {
                          await apiFetch(`/api/admin/rooms/${r.id}/open`, {
                            method: "POST",
                            body: JSON.stringify({ close_mode: "manual" }),
                          });
                        })
                      }
                      className="rounded-lg bg-emerald-600 px-2.5 py-1 font-bold text-white"
                    >
                      {r.status === "closed" ? "Re-open (Manual)" : "Open (Manual)"}
                    </button>
                    <input
                      value={
                        reopenMins[r.id] ??
                        (r.duration_minutes ? String(r.duration_minutes) : "15")
                      }
                      onChange={(e) =>
                        setReopenMins({ ...reopenMins, [r.id]: e.target.value })
                      }
                      type="number"
                      min={1}
                      className="w-14 rounded-lg border border-slate-200 bg-slate-50 px-2 py-1 text-center dark:border-slate-700 dark:bg-slate-800"
                    />
                    <button
                      onClick={() =>
                        runAction(async () => {
                          const mins = Number(
                            reopenMins[r.id] ?? r.duration_minutes ?? "15"
                          );
                          await apiFetch(`/api/admin/rooms/${r.id}/open`, {
                            method: "POST",
                            body: JSON.stringify({
                              close_mode: "timer",
                              duration_minutes: mins,
                            }),
                          });
                        })
                      }
                      className="rounded-lg bg-blue-600 px-2.5 py-1 font-bold text-white"
                    >
                      Open (Min)
                    </button>
                  </div>
                )}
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
              value={effectiveResRoomId}
              onChange={(e) => setResRoomId(e.target.value)}
              className="w-full rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 dark:border-slate-700 dark:bg-slate-800"
            >
              {openRooms.length === 0 ? (
                <option value="">No open rooms available</option>
              ) : (
                openRooms.map((r) => (
                  <option key={r.id} value={r.id}>
                    #{r.id} {r.title}
                  </option>
                ))
              )}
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
              disabled={!effectiveResRoomId || !resNumbers.trim() || !resBuyerName.trim()}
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
              value={effectiveDrawRoomId}
              onChange={(e) => {
                setDrawRoomId(e.target.value);
                setWinNumbers({});
              }}
              className="w-full rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 dark:border-slate-700 dark:bg-slate-800"
            >
              {undrawnRooms.length === 0 ? (
                <option value="">No undrawn rooms</option>
              ) : (
                undrawnRooms.map((r) => (
                  <option key={r.id} value={r.id}>
                    #{r.id} {r.title} ({r.status.toUpperCase()} • {r.tickets_sold} sold)
                  </option>
                ))
              )}
            </select>
            {selectedDrawRoom && (
              <div className="grid grid-cols-2 gap-2">
                {selectedDrawRoom.prize_tiers.map((tier) => (
                  <label key={tier.rank} className="block">
                    <span className="mb-1 block text-[11px] font-bold text-slate-500">
                      Rank #{tier.rank} ({formatBr(tier.amount_minor)})
                    </span>
                    <input
                      value={winNumbers[tier.rank] ?? ""}
                      onChange={(e) =>
                        setWinNumbers({ ...winNumbers, [tier.rank]: e.target.value })
                      }
                      placeholder={`Rank #${tier.rank} Ticket #`}
                      type="number"
                      min={1}
                      className="w-full rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 dark:border-slate-700 dark:bg-slate-800"
                    />
                  </label>
                ))}
              </div>
            )}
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
              disabled={
                !selectedDrawRoom ||
                selectedDrawRoom.prize_tiers.some(
                  (t) => !(winNumbers[t.rank] || "").trim()
                )
              }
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
            {(overview?.pending_deposits || []).map((d) => {
              const effectiveAmt =
                depAmts[d.id] ??
                (d.expected_amount_minor ? String(d.expected_amount_minor / 100) : "");
              return (
                <div
                  key={d.id}
                  className="rounded-2xl border border-slate-200 bg-white p-3 dark:border-slate-800 dark:bg-slate-900"
                >
                  <div className="flex items-start justify-between gap-2">
                    <div>
                      <div className="font-extrabold">
                        {d.deposit_code} • @{d.username || "user"} ({d.user_phone || "-"})
                      </div>
                      <div className="text-slate-500">
                        Method: {d.method} • Tx: {d.claimed_tx_ref || "-"} • Expected:{" "}
                        {d.expected_amount_minor ? formatBr(d.expected_amount_minor) : "-"}
                      </div>
                      {d.screenshot_caption && (
                        <div className="mt-0.5 text-[11px] text-slate-600 dark:text-slate-300">
                          Note: {d.screenshot_caption}
                        </div>
                      )}
                    </div>
                    {d.has_screenshot && (
                      <button
                        type="button"
                        onClick={() => openScreenshotPreview(d)}
                        className="inline-flex shrink-0 items-center gap-1 rounded-lg bg-blue-600 px-2.5 py-1 text-[11px] font-bold text-white shadow-xs"
                      >
                        <Eye className="h-3.5 w-3.5" /> View Photo
                      </button>
                    )}
                  </div>
                  <div className="mt-2 flex items-center gap-2">
                    <input
                      value={effectiveAmt}
                      onChange={(e) => setDepAmts({ ...depAmts, [d.id]: e.target.value })}
                      placeholder="Amount Br"
                      type="number"
                      min={1}
                      className="w-28 rounded-lg border border-slate-200 bg-slate-50 px-2 py-1 dark:border-slate-700 dark:bg-slate-800"
                    />
                    <button
                      disabled={!effectiveAmt.trim() || Number(effectiveAmt) <= 0}
                      onClick={() =>
                        runAction(() =>
                          apiFetch(`/api/admin/deposits/${d.id}/approve`, {
                            method: "POST",
                            body: JSON.stringify({
                              amount_etb: effectiveAmt.trim(),
                            }),
                          }).then(() => undefined)
                        )
                      }
                      className="inline-flex items-center gap-1 rounded-lg bg-emerald-600 px-2.5 py-1 font-bold text-white disabled:opacity-50"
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
              );
            })}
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

      {previewDep && (
        <div
          onClick={closePreview}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4 backdrop-blur-xs"
        >
          <div
            onClick={(e) => e.stopPropagation()}
            className="w-full max-w-md overflow-hidden rounded-2xl bg-white shadow-2xl dark:bg-slate-900"
          >
            <div className="flex items-center justify-between border-b border-slate-200 px-4 py-3 dark:border-slate-800">
              <div>
                <h3 className="text-sm font-extrabold text-slate-900 dark:text-white">
                  {previewDep.deposit_code} Receipt
                </h3>
                <p className="text-[11px] text-slate-500">
                  @{previewDep.username || "user"} • Tx: {previewDep.claimed_tx_ref || "-"} • Expected:{" "}
                  {previewDep.expected_amount_minor
                    ? formatBr(previewDep.expected_amount_minor)
                    : "-"}
                </p>
              </div>
              <button
                onClick={closePreview}
                className="rounded-full p-1 text-slate-500 hover:bg-slate-100 dark:hover:bg-slate-800"
              >
                <X className="h-5 w-5" />
              </button>
            </div>
            <div className="flex max-h-[70vh] items-center justify-center overflow-auto bg-slate-950 p-2">
              {previewLoading ? (
                <div className="py-12 text-xs font-semibold text-slate-300">
                  Loading screenshot...
                </div>
              ) : previewUrl ? (
                <img
                  src={previewUrl}
                  alt={`Deposit ${previewDep.deposit_code}`}
                  className="max-h-[65vh] w-auto rounded-lg object-contain"
                />
              ) : null}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
