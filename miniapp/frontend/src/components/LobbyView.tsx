import { useEffect, useRef, useState } from "react";
import { Clock, Play, Sparkles } from "lucide-react";
import { formatBr, t } from "../i18n";
import type { Lang, Room } from "../types";

interface Props {
  lang: Lang;
  rooms: Room[];
  onSelectRoom: (room: Room) => void;
  onRefresh: () => void;
}

export function formatCountdown(
  sec: number | null,
  closeMode: "manual" | "timer" = "timer"
): string {
  if (closeMode === "manual" || sec === null) return "Manual";
  const hrs = Math.floor(sec / 3600);
  const mins = Math.floor((sec % 3600) / 60);
  const secs = sec % 60;
  if (hrs > 0) {
    return `${String(hrs).padStart(2, "0")}:${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
  }
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
}

export function LobbyView({ lang, rooms, onSelectRoom, onRefresh }: Props) {
  const [tick, setTick] = useState(0);
  const lastExpiredRefreshRef = useRef<number>(0);

  useEffect(() => {
    const id = setInterval(() => setTick((v) => v + 1), 1000);
    return () => clearInterval(id);
  }, []);

  const getLiveSeconds = (r: Room): number | null => {
    if (r.close_mode === "manual") return null;
    if (r.status !== "open" || !r.selection_ends_at) return r.seconds_remaining;
    const diff = Math.floor((new Date(r.selection_ends_at).getTime() - Date.now()) / 1000);
    return Math.max(0, diff);
  };

  useEffect(() => {
    const hasNewlyExpired = rooms.some((r) => {
      if (r.status !== "open" || r.close_mode !== "timer" || !r.selection_ends_at) {
        return false;
      }
      return new Date(r.selection_ends_at).getTime() <= Date.now();
    });
    if (hasNewlyExpired && Date.now() - lastExpiredRefreshRef.current > 4000) {
      lastExpiredRefreshRef.current = Date.now();
      onRefresh();
    }
  }, [tick, rooms, onRefresh]);

  void tick;

  const activeRooms = rooms.filter((r) => r.status === "open" || r.status === "closed");

  return (
    <div className="space-y-4 pb-24">
      <div className="relative overflow-hidden rounded-2xl bg-gradient-to-br from-slate-900 via-teal-900 to-emerald-800 p-4 text-white shadow-lg">
        <div className="mb-2 inline-flex items-center gap-1.5 rounded-full bg-white/10 px-2.5 py-1 text-[10px] font-bold tracking-wider uppercase text-amber-300">
          <Sparkles className="h-3 w-3" />
          {t(lang, "heroBadge")}
        </div>
        <h2 className="text-xl font-extrabold leading-tight">{t(lang, "heroTitle")}</h2>
        <p className="mt-1 text-xs text-slate-200/90">{t(lang, "heroDesc")}</p>
        <div className="mt-3 flex flex-wrap items-center gap-1.5 text-[11px] font-semibold">
          <span className="rounded-lg bg-white/15 px-2 py-1">{t(lang, "step1")}</span>
          <span>→</span>
          <span className="rounded-lg bg-white/15 px-2 py-1">{t(lang, "step2")}</span>
          <span>→</span>
          <span className="rounded-lg bg-white/15 px-2 py-1">{t(lang, "step3")}</span>
        </div>
      </div>

      <div className="flex items-center justify-between px-1">
        <h3 className="text-sm font-bold text-slate-700 dark:text-slate-200">
          {t(lang, "roomsTitle")}
        </h3>
        <button
          onClick={onRefresh}
          className="text-xs font-semibold text-teal-600 hover:underline dark:text-teal-400"
        >
          ↻ {t(lang, "refresh")}
        </button>
      </div>

      {activeRooms.length === 0 ? (
        <div className="rounded-2xl border border-slate-200 bg-white p-6 text-center text-sm text-slate-500 dark:border-slate-800 dark:bg-slate-900 dark:text-slate-400">
          No rooms available right now. Check back soon!
        </div>
      ) : (
        <div className="space-y-4">
          {activeRooms.map((room) => {
            const liveSec = getLiveSeconds(room);
            const timerExpired =
              room.close_mode === "timer" && room.status === "open" && liveSec === 0;
            const effectiveStatus = timerExpired ? "closed" : room.status;
            const tierLabel = room.prize_tiers
              .map((p) => `#${p.rank}: ${formatBr(p.amount_minor)}`)
              .join(" • ");

            return (
              <div
                key={room.id}
                className="overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-sm dark:border-slate-800 dark:bg-slate-900"
              >
                <div className="tibeb-strip" />
                <div className="p-4">
                  <div className="flex items-start justify-between gap-2">
                    <div>
                      <div className="flex flex-wrap items-center gap-2">
                        <h4 className="text-lg font-extrabold text-slate-900 dark:text-white">
                          {room.title}
                        </h4>
                        <span className="rounded-full bg-emerald-50 px-2.5 py-0.5 text-xs font-bold text-emerald-700 dark:bg-emerald-950 dark:text-emerald-300">
                          + {room.category_tag} • 1-{room.capacity}
                        </span>
                      </div>
                      <div className="mt-1.5 inline-flex items-center gap-1 rounded-md bg-teal-50 px-2 py-0.5 text-[11px] font-semibold text-teal-700 dark:bg-teal-950/60 dark:text-teal-300">
                        <Play className="h-3 w-3" />
                        {t(lang, "videoEvidence")}
                      </div>
                    </div>

                    <div
                      className={`flex flex-col items-end rounded-xl px-3 py-1.5 text-right ${
                        effectiveStatus === "open"
                          ? "bg-emerald-50 dark:bg-emerald-950/50"
                          : "bg-amber-50 dark:bg-amber-950/50"
                      }`}
                    >
                      <span
                        className={`text-[10px] font-bold uppercase ${
                          effectiveStatus === "open"
                            ? "text-emerald-700 dark:text-emerald-300"
                            : "text-amber-700 dark:text-amber-300"
                        }`}
                      >
                        {effectiveStatus}
                      </span>
                      <span
                        className={`inline-flex items-center gap-1 text-sm font-extrabold ${
                          effectiveStatus === "open"
                            ? "text-emerald-800 dark:text-emerald-200"
                            : "text-amber-800 dark:text-amber-200"
                        }`}
                      >
                        <Clock className="h-3.5 w-3.5" />
                        {effectiveStatus === "open"
                          ? room.close_mode === "manual"
                            ? t(lang, "manualClose")
                            : formatCountdown(liveSec, room.close_mode)
                          : room.round_code}
                      </span>
                    </div>
                  </div>

                  <p className="mt-2.5 text-xs font-semibold text-slate-600 dark:text-slate-300">
                    {room.prize_tiers.length} {t(lang, "winners")} ({tierLabel})
                  </p>

                  <div className="mt-3 grid grid-cols-3 gap-2">
                    <div className="rounded-xl bg-slate-50 p-2.5 text-center dark:bg-slate-800/80">
                      <div className="text-[10px] font-semibold text-slate-500 dark:text-slate-400">
                        {t(lang, "stake")}
                      </div>
                      <div className="mt-0.5 text-sm font-extrabold text-orange-600 dark:text-orange-400">
                        {formatBr(room.stake_minor)}
                      </div>
                    </div>
                    <div className="rounded-xl bg-slate-50 p-2.5 text-center dark:bg-slate-800/80">
                      <div className="text-[10px] font-semibold text-slate-500 dark:text-slate-400">
                        {t(lang, "totalPrize")}
                      </div>
                      <div className="mt-0.5 text-sm font-extrabold text-emerald-600 dark:text-emerald-400">
                        {formatBr(room.total_prize_minor)}
                      </div>
                    </div>
                    <div className="rounded-xl bg-slate-50 p-2.5 text-center dark:bg-slate-800/80">
                      <div className="text-[10px] font-semibold text-slate-500 dark:text-slate-400">
                        {t(lang, "ticketsSold")}
                      </div>
                      <div className="mt-0.5 text-sm font-extrabold text-slate-900 dark:text-white">
                        {room.tickets_sold}/{room.capacity}
                      </div>
                    </div>
                  </div>

                  <button
                    onClick={() => onSelectRoom(room)}
                    className="mt-3 w-full rounded-xl bg-gradient-to-r from-emerald-500 via-teal-600 to-blue-600 py-2.5 text-sm font-bold text-white shadow transition active:scale-[0.99]"
                  >
                    {t(lang, "enterRoom")}
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
