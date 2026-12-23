import { useState } from "react";
import { Play, RefreshCw } from "lucide-react";
import { formatBr, t } from "../i18n";
import type { HistoryItem, HistoryResponse, Lang } from "../types";
import { VideoModal } from "./VideoModal";

interface Props {
  lang: Lang;
  history: HistoryResponse | null;
  onRefresh: () => void;
}

export function HistoryView({ lang, history, onRefresh }: Props) {
  const [videoItem, setVideoItem] = useState<HistoryItem | null>(null);

  const summary = history?.summary || {
    total_tickets: 0,
    total_wins: 0,
    total_prizes_minor: 0,
  };
  const items = history?.items || [];

  return (
    <div className="space-y-4 pb-24">
      <div className="flex items-center justify-between rounded-2xl border border-slate-200 bg-white p-4 shadow-sm dark:border-slate-800 dark:bg-slate-900">
        <div>
          <h2 className="text-base font-extrabold text-slate-900 dark:text-white">
            {t(lang, "myHistory")}
          </h2>
          <p className="text-xs text-slate-500 dark:text-slate-400">
            {t(lang, "historySub")}
          </p>
        </div>
        <button
          onClick={onRefresh}
          className="inline-flex items-center gap-1 rounded-full bg-slate-100 px-3 py-1.5 text-xs font-bold text-slate-700 hover:bg-slate-200 dark:bg-slate-800 dark:text-slate-200"
        >
          <RefreshCw className="h-3.5 w-3.5" /> {t(lang, "refresh")}
        </button>
      </div>

      <div className="grid grid-cols-3 gap-2.5">
        <div className="rounded-2xl border border-slate-200 bg-white p-3 text-center shadow-sm dark:border-slate-800 dark:bg-slate-900">
          <div className="text-[11px] font-semibold text-slate-500">{t(lang, "tickets")}</div>
          <div className="mt-1 text-xl font-extrabold text-slate-900 dark:text-white">
            {summary.total_tickets}
          </div>
        </div>
        <div className="rounded-2xl border border-slate-200 bg-white p-3 text-center shadow-sm dark:border-slate-800 dark:bg-slate-900">
          <div className="text-[11px] font-semibold text-slate-500">{t(lang, "wins")}</div>
          <div className="mt-1 text-xl font-extrabold text-emerald-600 dark:text-emerald-400">
            {summary.total_wins}
          </div>
        </div>
        <div className="rounded-2xl border border-slate-200 bg-white p-3 text-center shadow-sm dark:border-slate-800 dark:bg-slate-900">
          <div className="text-[11px] font-semibold text-slate-500">{t(lang, "prizes")}</div>
          <div className="mt-1 text-xl font-extrabold text-amber-500">
            {formatBr(summary.total_prizes_minor)}
          </div>
        </div>
      </div>

      {items.length === 0 ? (
        <div className="rounded-2xl border border-slate-200 bg-white p-6 text-center text-sm text-slate-500 dark:border-slate-800 dark:bg-slate-900">
          No tickets purchased yet.
        </div>
      ) : (
        <div className="space-y-3">
          {items.map((item) => {
            const hasVideo = Boolean(item.video_url || item.has_telegram_video);
            return (
              <div
                key={item.id}
                className="rounded-2xl border border-slate-200 bg-white p-3.5 shadow-sm dark:border-slate-800 dark:bg-slate-900"
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-3">
                    <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-gradient-to-br from-blue-600 to-teal-500 text-sm font-extrabold text-white shadow">
                      #{item.ticket_number}
                    </div>
                    <div>
                      <div className="text-sm font-extrabold text-slate-900 dark:text-white">
                        {item.room_title}
                        {item.win_rank ? ` • Rank #${item.win_rank}` : ""}
                      </div>
                      <div className="text-[11px] text-slate-500 dark:text-slate-400">
                        {item.round_code} • Stake {formatBr(item.stake_minor)}
                      </div>
                    </div>
                  </div>

                  <div>
                    {item.status === "won" ? (
                      <span className="rounded-full bg-emerald-100 px-2.5 py-1 text-xs font-extrabold text-emerald-700 dark:bg-emerald-950 dark:text-emerald-300">
                        +{formatBr(item.prize_won_minor)}
                      </span>
                    ) : item.status === "lost" ? (
                      <span className="text-xs font-bold text-slate-400">LOST</span>
                    ) : (
                      <span className="rounded-full bg-blue-50 px-2.5 py-1 text-xs font-bold text-blue-700 dark:bg-blue-950 dark:text-blue-300">
                        ACTIVE
                      </span>
                    )}
                  </div>
                </div>

                {hasVideo && (
                  <button
                    onClick={() => setVideoItem(item)}
                    className="mt-3 flex w-full items-center justify-center gap-1.5 rounded-xl bg-emerald-50 py-2 text-xs font-bold text-emerald-700 hover:bg-emerald-100 dark:bg-emerald-950/60 dark:text-emerald-300"
                  >
                    <Play className="h-3.5 w-3.5" /> {t(lang, "watchVideo")}
                  </button>
                )}
              </div>
            );
          })}
        </div>
      )}

      {videoItem && (
        <VideoModal
          roomId={videoItem.room_id}
          title={`${videoItem.room_title} (#${videoItem.ticket_number})`}
          videoUrl={videoItem.video_url}
          youtubeEmbedId={videoItem.youtube_embed_id}
          hasTelegramVideo={videoItem.has_telegram_video}
          onClose={() => setVideoItem(null)}
        />
      )}
    </div>
  );
}
