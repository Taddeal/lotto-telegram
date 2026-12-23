import { X } from "lucide-react";
import { getInitData } from "../api";

interface Props {
  roomId: number;
  title: string;
  videoUrl: string | null;
  youtubeEmbedId: string | null;
  hasTelegramVideo: boolean;
  onClose: () => void;
}

export function VideoModal({
  roomId,
  title,
  videoUrl,
  youtubeEmbedId,
  hasTelegramVideo,
  onClose,
}: Props) {
  const initData = encodeURIComponent(getInitData());
  const streamUrl = `/api/videos/${roomId}?initData=${initData}`;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4 backdrop-blur-xs">
      <div className="w-full max-w-md overflow-hidden rounded-2xl bg-white shadow-2xl dark:bg-slate-900">
        <div className="flex items-center justify-between border-b border-slate-200 px-4 py-3 dark:border-slate-800">
          <h3 className="font-bold text-slate-900 dark:text-white">{title}</h3>
          <button
            onClick={onClose}
            className="rounded-full p-1 text-slate-500 hover:bg-slate-100 dark:hover:bg-slate-800"
          >
            <X className="h-5 w-5" />
          </button>
        </div>

        <div className="bg-black">
          {youtubeEmbedId ? (
            <div className="aspect-video w-full">
              <iframe
                className="h-full w-full"
                src={`https://www.youtube.com/embed/${youtubeEmbedId}?autoplay=1`}
                title={title}
                allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture"
                allowFullScreen
              />
            </div>
          ) : hasTelegramVideo ? (
            <video className="max-h-[65vh] w-full" controls autoPlay playsInline src={streamUrl} />
          ) : videoUrl ? (
            <video className="max-h-[65vh] w-full" controls autoPlay playsInline src={videoUrl} />
          ) : (
            <div className="p-8 text-center text-sm text-slate-300">
              No draw video uploaded yet.
            </div>
          )}
        </div>

        {videoUrl && (
          <div className="flex justify-end px-4 py-2.5">
            <a
              href={videoUrl}
              target="_blank"
              rel="noreferrer"
              className="text-xs font-semibold text-teal-600 hover:underline dark:text-teal-400"
            >
              Open original link ↗
            </a>
          </div>
        )}
      </div>
    </div>
  );
}
