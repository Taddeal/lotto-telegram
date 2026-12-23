import { Globe, Moon, Phone, Sun } from "lucide-react";
import type { Lang, UserMe } from "../types";

interface Props {
  lang: Lang;
  dark: boolean;
  me: UserMe;
  onToggleLang: () => void;
  onToggleDark: () => void;
  onRequestPhone: () => void;
}

export function ProfileView({
  lang,
  dark,
  me,
  onToggleLang,
  onToggleDark,
  onRequestPhone,
}: Props) {
  return (
    <div className="space-y-4 pb-24">
      <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm dark:border-slate-800 dark:bg-slate-900">
        <h2 className="text-lg font-extrabold text-slate-900 dark:text-white">
          {me.first_name || me.username || "Player"}
        </h2>
        <p className="text-xs text-slate-500 dark:text-slate-400">
          @{me.username || "no_username"} • ID {me.telegram_user_id}
        </p>

        <div className="mt-4 flex items-center justify-between rounded-xl bg-slate-50 p-3 dark:bg-slate-800">
          <div className="flex items-center gap-2.5">
            <Phone className="h-4 w-4 text-teal-600" />
            <div>
              <div className="text-xs font-bold text-slate-800 dark:text-white">
                Verified Telebirr Phone
              </div>
              <div className="text-xs text-slate-500">{me.masked_phone}</div>
            </div>
          </div>
          {!me.phone_verified && (
            <button
              onClick={onRequestPhone}
              className="rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-bold text-white"
            >
              Verify
            </button>
          )}
        </div>
      </div>

      <div className="space-y-2 rounded-2xl border border-slate-200 bg-white p-4 shadow-sm dark:border-slate-800 dark:bg-slate-900">
        <button
          onClick={onToggleLang}
          className="flex w-full items-center justify-between rounded-xl bg-slate-50 px-3 py-3 text-sm font-bold text-slate-800 dark:bg-slate-800 dark:text-white"
        >
          <span className="inline-flex items-center gap-2">
            <Globe className="h-4 w-4 text-blue-600" /> Language / ቋንቋ
          </span>
          <span className="rounded-full bg-blue-100 px-2.5 py-0.5 text-xs text-blue-700 dark:bg-blue-950 dark:text-blue-300">
            {lang === "en" ? "English" : "አማርኛ"}
          </span>
        </button>

        <button
          onClick={onToggleDark}
          className="flex w-full items-center justify-between rounded-xl bg-slate-50 px-3 py-3 text-sm font-bold text-slate-800 dark:bg-slate-800 dark:text-white"
        >
          <span className="inline-flex items-center gap-2">
            {dark ? <Moon className="h-4 w-4 text-amber-400" /> : <Sun className="h-4 w-4 text-amber-500" />}
            Theme
          </span>
          <span className="rounded-full bg-slate-200 px-2.5 py-0.5 text-xs text-slate-700 dark:bg-slate-700 dark:text-slate-200">
            {dark ? "Dark" : "Light"}
          </span>
        </button>
      </div>
    </div>
  );
}
