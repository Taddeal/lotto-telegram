import { useEffect, useRef, useState } from "react";
import { AlertTriangle, CheckCircle2, Play, Zap } from "lucide-react";
import { ApiError, apiFetch } from "../api";
import { formatBr, t } from "../i18n";
import type { Lang, Room } from "../types";
import { formatCountdown } from "./LobbyView";
import { VideoModal } from "./VideoModal";

interface Props {
  lang: Lang;
  room: Room;
  mainBalanceMinor: number;
  onBack: () => void;
  onPurchased: (updatedRoom: Room, newBalanceMinor: number) => void;
  onGoToDeposit: (shortfallMinor: number) => void;
}

export function RoomDetailView({
  lang,
  room: initialRoom,
  mainBalanceMinor,
  onBack,
  onPurchased,
  onGoToDeposit,
}: Props) {
  const [room, setRoom] = useState<Room>(initialRoom);
  const [selected, setSelected] = useState<number[]>([]);
  const [buying, setBuying] = useState(false);
  const [feedback, setFeedback] = useState<string | null>(null);
  const [shortfallMinor, setShortfallMinor] = useState<number | null>(null);
  const [showVideo, setShowVideo] = useState(false);
  const [nowMs, setNowMs] = useState(() => Date.now());
  const expiredSyncDoneRef = useRef<number | null>(null);

  useEffect(() => {
    setRoom(initialRoom);
  }, [initialRoom]);

  useEffect(() => {
    expiredSyncDoneRef.current = null;
  }, [room.id, room.selection_ends_at]);

  useEffect(() => {
    const tId = setInterval(() => setNowMs(Date.now()), 1000);
    const rId = setInterval(async () => {
      try {
        const fresh = await apiFetch<Room>(`/api/rooms/${room.id}`);
        setRoom(fresh);
      } catch {
        // Ignore transient poll errors
      }
    }, 5000);
    return () => {
      clearInterval(tId);
      clearInterval(rId);
    };
  }, [room.id]);

  const soldSet = new Set(room.sold_numbers);
  const reservedSet = new Set(room.reserved_numbers);
  const mySet = new Set(room.my_numbers);
  const selectedSet = new Set(selected);

  const liveSeconds =
    room.close_mode === "timer" && room.status === "open" && room.selection_ends_at
      ? Math.max(0, Math.floor((new Date(room.selection_ends_at).getTime() - nowMs) / 1000))
      : null;

  const timerExpired =
    room.close_mode === "timer" && room.status === "open" && liveSeconds === 0;
  const effectiveStatus = timerExpired ? "closed" : room.status;

  useEffect(() => {
    if (!timerExpired || expiredSyncDoneRef.current === room.id) return;
    expiredSyncDoneRef.current = room.id;
    setSelected([]);
    apiFetch<Room>(`/api/rooms/${room.id}`)
      .then((fresh) => setRoom(fresh))
      .catch(() => undefined);
  }, [timerExpired, room.id]);

  const progressPct =
    effectiveStatus !== "open"
      ? 0
      : room.close_mode === "manual"
      ? 100
      : room.duration_minutes && liveSeconds !== null
      ? Math.min(100, Math.max(5, Math.round((liveSeconds / (room.duration_minutes * 60)) * 100)))
      : 100;

  const maxAllowedMore =
    room.max_picks_per_user !== null
      ? Math.max(0, room.max_picks_per_user - room.my_numbers.length)
      : room.capacity;

  const toggleNumber = (num: number) => {
    if (effectiveStatus !== "open" || soldSet.has(num) || reservedSet.has(num)) return;
    window.Telegram?.WebApp?.HapticFeedback?.impactOccurred?.("light");
    setFeedback(null);
    setShortfallMinor(null);
    if (selectedSet.has(num)) {
      setSelected((prev) => prev.filter((n) => n !== num));
      return;
    }
    if (selected.length >= maxAllowedMore) {
      setFeedback(`Max ${room.max_picks_per_user} numbers allowed in this room.`);
      return;
    }
    setSelected((prev) => [...prev, num].sort((a, b) => a - b));
  };

  const handleRandomPick = () => {
    if (effectiveStatus !== "open") return;
    const available: number[] = [];
    for (let n = 1; n <= room.capacity; n++) {
      if (!soldSet.has(n) && !reservedSet.has(n) && !selectedSet.has(n)) {
        available.push(n);
      }
    }
    if (available.length === 0 || selected.length >= maxAllowedMore) return;
    const chosen = available[Math.floor(Math.random() * available.length)];
    toggleNumber(chosen);
  };

  const totalCost = selected.length * room.stake_minor;

  const handleBuy = async () => {
    if (selected.length === 0 || buying) return;
    if (mainBalanceMinor < totalCost) {
      const gap = totalCost - mainBalanceMinor;
      setShortfallMinor(gap);
      setFeedback(
        `${t(lang, "insufficientTitle")}: Need ${formatBr(totalCost)}, you have ${formatBr(mainBalanceMinor)}.`
      );
      return;
    }
    setBuying(true);
    setFeedback(null);
    setShortfallMinor(null);
    try {
      const res = await apiFetch<{
        purchased_numbers: number[];
        main_balance_minor: number;
        room: Room;
      }>(`/api/rooms/${room.id}/buy`, {
        method: "POST",
        body: JSON.stringify({ numbers: selected }),
      });
      setRoom(res.room);
      setSelected([]);
      onPurchased(res.room, res.main_balance_minor);
      setFeedback(`Purchased #${res.purchased_numbers.join(", #")}!`);
    } catch (err) {
      if (err instanceof ApiError && err.status === 402) {
        const gap = Number(err.payload.shortfall_minor || 0);
        setShortfallMinor(gap);
      }
      setFeedback(err instanceof Error ? err.message : "Purchase failed");
    } finally {
      setBuying(false);
    }
  };

  return (
    <div className="space-y-4 pb-28">
      <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm dark:border-slate-800 dark:bg-slate-900">
        <div className="flex items-center justify-between gap-2">
          <button
            onClick={onBack}
            className="rounded-full bg-slate-100 px-3 py-1 text-xs font-bold text-slate-700 hover:bg-slate-200 dark:bg-slate-800 dark:text-slate-200"
          >
            {t(lang, "allPots")}
          </button>
          <span className="text-xs font-semibold text-slate-500 dark:text-slate-400">
            {room.round_code} • Round #{room.round_number}
          </span>
        </div>

        <div className="mt-3 flex items-start justify-between gap-2">
          <div>
            <span
              className={`inline-block rounded-full px-2.5 py-0.5 text-[11px] font-bold ${
                effectiveStatus === "open"
                  ? "bg-emerald-50 text-emerald-700 dark:bg-emerald-950 dark:text-emerald-300"
                  : "bg-amber-50 text-amber-700 dark:bg-amber-950 dark:text-amber-300"
              }`}
            >
              {effectiveStatus === "open"
                ? t(lang, "selectionOpen")
                : effectiveStatus === "closed"
                ? t(lang, "selectionClosed")
                : t(lang, "drawnLabel")}
            </span>
            <h2 className="mt-1.5 text-xl font-extrabold text-slate-900 dark:text-white">
              {room.title} (1–{room.capacity})
            </h2>
          </div>

          <div className="rounded-xl bg-slate-100 px-3 py-2 text-right dark:bg-slate-800">
            <div className="text-[10px] font-bold uppercase text-slate-500 dark:text-slate-400">
              {effectiveStatus !== "open"
                ? "STATUS"
                : room.close_mode === "manual"
                ? t(lang, "closeModeLabel")
                : t(lang, "selectionEnds")}
            </div>
            <div className="text-lg font-extrabold text-slate-900 dark:text-white">
              {effectiveStatus !== "open"
                ? effectiveStatus === "closed"
                  ? "00:00 • CLOSED"
                  : "DRAWN"
                : room.close_mode === "manual"
                ? t(lang, "manualCloseFull")
                : formatCountdown(liveSeconds, "timer")}
            </div>
          </div>
        </div>

        <div className="mt-3 h-2 w-full overflow-hidden rounded-full bg-slate-200 dark:bg-slate-800">
          <div
            className="h-full rounded-full bg-gradient-to-r from-indigo-600 via-teal-500 to-emerald-500 transition-all"
            style={{ width: `${progressPct}%` }}
          />
        </div>

        <div className="mt-3 grid grid-cols-2 gap-2.5">
          <div className="rounded-xl bg-slate-50 p-2.5 dark:bg-slate-800/70">
            <div className="text-[10px] font-bold text-slate-500">{t(lang, "totalPrize")}</div>
            <div className="text-base font-extrabold text-emerald-600 dark:text-emerald-400">
              {formatBr(room.total_prize_minor)}
            </div>
          </div>
          <div className="rounded-xl bg-slate-50 p-2.5 dark:bg-slate-800/70">
            <div className="text-[10px] font-bold text-slate-500">{t(lang, "stake")}</div>
            <div className="text-base font-extrabold text-slate-900 dark:text-white">
              {formatBr(room.stake_minor)}
            </div>
          </div>
          <div className="rounded-xl bg-slate-50 p-2.5 dark:bg-slate-800/70">
            <div className="text-[10px] font-bold text-slate-500">{t(lang, "ticketsSold")}</div>
            <div className="text-base font-extrabold text-slate-900 dark:text-white">
              {room.tickets_sold} / {room.capacity}
            </div>
          </div>
          <div className="rounded-xl bg-slate-50 p-2.5 dark:bg-slate-800/70">
            <div className="text-[10px] font-bold text-slate-500">{t(lang, "yourPicks")}</div>
            <div className="text-base font-extrabold text-amber-600 dark:text-amber-400">
              {room.my_numbers.length + selected.length} / {room.max_picks_per_user ?? "∞"}
            </div>
          </div>
        </div>

        {effectiveStatus === "closed" && !room.draw && (
          <div className="mt-3 rounded-xl border border-amber-300 bg-amber-50 p-3 text-xs font-semibold text-amber-900 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-200">
            {room.close_mode === "timer"
              ? t(lang, "timerEndedBanner")
              : t(lang, "roomClosedBanner")}
          </div>
        )}

        {room.draw && (
          <div className="mt-3 rounded-xl border border-emerald-200 bg-emerald-50 p-3 dark:border-emerald-900 dark:bg-emerald-950/40">
            <div className="flex items-center justify-between">
              <span className="text-xs font-extrabold text-emerald-800 dark:text-emerald-200">
                🏆 Draw Winners
              </span>
              {(room.draw.video_url || room.draw.has_telegram_video) && (
                <button
                  onClick={() => setShowVideo(true)}
                  className="inline-flex items-center gap-1 rounded-lg bg-emerald-600 px-2.5 py-1 text-xs font-bold text-white"
                >
                  <Play className="h-3 w-3" /> {t(lang, "watchVideo")}
                </button>
              )}
            </div>
            <div className="mt-2 space-y-1 text-xs text-slate-700 dark:text-slate-200">
              {room.draw.winners.map((w) => (
                <div key={w.rank} className="flex justify-between font-semibold">
                  <span>
                    Rank #{w.rank} • Ticket #{w.ticket_number} ({w.public_display})
                  </span>
                  <span className="text-emerald-700 dark:text-emerald-300">
                    +{formatBr(w.prize_minor)}
                  </span>
                </div>
              ))}
            </div>
          </div>
        )}
      </div>

      <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm dark:border-slate-800 dark:bg-slate-900">
        <div className="flex items-center justify-between gap-2">
          <div>
            <h3 className="text-sm font-extrabold text-slate-900 dark:text-white">
              {t(lang, "pickTitle")}
            </h3>
            <p className="text-[11px] text-slate-500 dark:text-slate-400">
              {formatBr(room.stake_minor)} each
            </p>
          </div>
          {effectiveStatus === "open" && (
            <button
              onClick={handleRandomPick}
              className="inline-flex items-center gap-1 rounded-full bg-blue-600 px-3 py-1.5 text-xs font-bold text-white shadow active:scale-95"
            >
              <Zap className="h-3.5 w-3.5" /> {t(lang, "randomEta")}
            </button>
          )}
        </div>

        <div className="mt-3 flex flex-wrap gap-2 text-[10px] font-bold">
          <span className="inline-flex items-center gap-1 text-slate-600 dark:text-slate-300">
            <span className="h-2.5 w-2.5 rounded-sm border border-slate-300 bg-slate-100 dark:bg-slate-800" />
            {t(lang, "availableLegend")}
          </span>
          <span className="inline-flex items-center gap-1 text-blue-600">
            <span className="h-2.5 w-2.5 rounded-sm bg-blue-600" />
            {t(lang, "selectedLegend")}
          </span>
          <span className="inline-flex items-center gap-1 text-emerald-600">
            <span className="h-2.5 w-2.5 rounded-sm bg-emerald-500" />
            {t(lang, "mineLegend")}
          </span>
          <span className="inline-flex items-center gap-1 text-amber-600">
            <span className="h-2.5 w-2.5 rounded-sm bg-amber-400" />
            {t(lang, "reservedLegend")}
          </span>
          <span className="inline-flex items-center gap-1 text-rose-500">
            <span className="h-2.5 w-2.5 rounded-sm bg-rose-200 dark:bg-rose-900" />
            {t(lang, "soldLegend")}
          </span>
        </div>

        <div className="mt-3 grid grid-cols-5 gap-2">
          {Array.from({ length: room.capacity }, (_, idx) => idx + 1).map((num) => {
            const isMine = mySet.has(num);
            const isSold = soldSet.has(num);
            const isReserved = reservedSet.has(num);
            const isSelected = selectedSet.has(num);

            let cls =
              "border-slate-200 bg-slate-50 text-slate-800 hover:border-blue-400 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100";
            if (isMine) {
              cls = "border-emerald-500 bg-emerald-500 text-white";
            } else if (isSold) {
              cls =
                "cursor-not-allowed border-rose-200 bg-rose-50 text-rose-400 line-through dark:border-rose-900 dark:bg-rose-950/40";
            } else if (isReserved) {
              cls =
                "cursor-not-allowed border-amber-300 bg-amber-100 text-amber-800 dark:border-amber-700 dark:bg-amber-950/60 dark:text-amber-300";
            } else if (isSelected) {
              cls = "border-blue-600 bg-blue-600 text-white shadow-md scale-[1.03]";
            }

            return (
              <button
                key={num}
                disabled={effectiveStatus !== "open" || isSold || isReserved}
                onClick={() => toggleNumber(num)}
                className={`rounded-xl border py-2.5 text-sm font-extrabold transition ${cls}`}
              >
                {num}
              </button>
            );
          })}
        </div>

        {feedback && (
          <div
            className={`mt-3 rounded-xl p-3 text-xs font-semibold ${
              shortfallMinor !== null
                ? "border border-amber-300 bg-amber-50 text-amber-900 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-200"
                : "border border-emerald-200 bg-emerald-50 text-emerald-800 dark:border-emerald-800 dark:bg-emerald-950/40 dark:text-emerald-200"
            }`}
          >
            <div className="flex items-start gap-2">
              {shortfallMinor !== null ? (
                <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
              ) : (
                <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" />
              )}
              <div className="flex-1">
                <p>{feedback}</p>
                {shortfallMinor !== null && (
                  <button
                    onClick={() => onGoToDeposit(shortfallMinor)}
                    className="mt-2 rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-bold text-white"
                  >
                    {t(lang, "depositNow")} ({formatBr(shortfallMinor)}+)
                  </button>
                )}
              </div>
            </div>
          </div>
        )}

        {selected.length > 0 && effectiveStatus === "open" && (
          <div className="mt-4 flex items-center justify-between rounded-xl bg-slate-900 p-3 text-white dark:bg-slate-800">
            <div>
              <div className="text-[11px] text-slate-300">
                #{selected.join(", #")} ({selected.length}x)
              </div>
              <div className="text-base font-extrabold">{formatBr(totalCost)}</div>
            </div>
            <button
              onClick={handleBuy}
              disabled={buying}
              className="rounded-xl bg-gradient-to-r from-emerald-500 to-teal-500 px-4 py-2 text-sm font-bold text-white disabled:opacity-60"
            >
              {buying ? "..." : t(lang, "buySelected")}
            </button>
          </div>
        )}
      </div>

      {showVideo && room.draw && (
        <VideoModal
          roomId={room.id}
          title={room.title}
          videoUrl={room.draw.video_url || room.video_url}
          youtubeEmbedId={room.youtube_embed_id}
          hasTelegramVideo={room.draw.has_telegram_video || room.has_telegram_video}
          onClose={() => setShowVideo(false)}
        />
      )}
    </div>
  );
}
