import { useCallback, useEffect, useState } from "react";
import {
  Gamepad2,
  History as HistoryIcon,
  Moon,
  Shield,
  Sparkles,
  Sun,
  User as UserIcon,
  Wallet as WalletIcon,
} from "lucide-react";
import { apiFetch } from "./api";
import { AdminView } from "./components/AdminView";
import { HistoryView } from "./components/HistoryView";
import { LobbyView } from "./components/LobbyView";
import { ProfileView } from "./components/ProfileView";
import { RoomDetailView } from "./components/RoomDetailView";
import { WalletView } from "./components/WalletView";
import { formatBr, t } from "./i18n";
import type {
  AdminOverview,
  HistoryResponse,
  Lang,
  Room,
  TabKey,
  UserMe,
  WalletData,
} from "./types";

export default function App() {
  const [lang, setLang] = useState<Lang>(() =>
    (localStorage.getItem("equb_lang") as Lang) || "en"
  );
  const [dark, setDark] = useState<boolean>(
    () => localStorage.getItem("equb_dark") === "1"
  );
  const [tab, setTab] = useState<TabKey>("game");
  const [me, setMe] = useState<UserMe | null>(null);
  const [rooms, setRooms] = useState<Room[]>([]);
  const [selectedRoom, setSelectedRoom] = useState<Room | null>(null);
  const [history, setHistory] = useState<HistoryResponse | null>(null);
  const [wallet, setWallet] = useState<WalletData | null>(null);
  const [adminOverview, setAdminOverview] = useState<AdminOverview | null>(null);
  const [shortfallDeposit, setShortfallDeposit] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    window.Telegram?.WebApp?.ready();
    window.Telegram?.WebApp?.expand();
  }, []);

  useEffect(() => {
    document.documentElement.classList.toggle("dark", dark);
    localStorage.setItem("equb_dark", dark ? "1" : "0");
  }, [dark]);

  useEffect(() => {
    localStorage.setItem("equb_lang", lang);
  }, [lang]);

  const loadCore = useCallback(async () => {
    try {
      setError(null);
      const userMe = await apiFetch<UserMe>("/api/me");
      setMe(userMe);
      const roomList = await apiFetch<Room[]>("/api/rooms");
      setRooms(roomList);
      if (selectedRoom) {
        const refreshed = roomList.find((r) => r.id === selectedRoom.id);
        if (refreshed) setSelectedRoom(refreshed);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load app");
    }
  }, [selectedRoom]);

  const loadTab = useCallback(
    async (activeTab: TabKey, userMe: UserMe | null) => {
      if (activeTab === "history") {
        setHistory(await apiFetch<HistoryResponse>("/api/history"));
      } else if (activeTab === "wallet") {
        setWallet(await apiFetch<WalletData>("/api/wallet"));
      } else if (activeTab === "admin" && userMe?.is_admin) {
        setAdminOverview(await apiFetch<AdminOverview>("/api/admin/overview"));
      }
    },
    []
  );

  useEffect(() => {
    loadCore();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (me) {
      loadTab(tab, me).catch(() => undefined);
    }
  }, [tab, me, loadTab]);

  const handleRequestPhone = () => {
    if (window.Telegram?.WebApp?.requestContact) {
      window.Telegram.WebApp.requestContact(() => {
        setTimeout(() => {
          loadCore();
        }, 1200);
      });
    } else {
      setError("Send /phone in the Telegram bot chat to share your verified phone.");
    }
  };

  return (
    <div className="min-h-screen bg-slate-100 text-slate-900 dark:bg-slate-950 dark:text-slate-100">
      <div className="tibeb-strip" />

      <header className="sticky top-0 z-30 border-b border-slate-200 bg-white/95 px-4 py-3 backdrop-blur dark:border-slate-800 dark:bg-slate-900/95">
        <div className="mx-auto flex max-w-md items-center justify-between gap-2">
          <div className="flex items-center gap-2.5">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-gradient-to-br from-teal-500 to-blue-600 text-white shadow">
              <Sparkles className="h-5 w-5" />
            </div>
            <div>
              <div className="text-sm font-black tracking-tight text-amber-500">
                {t(lang, "appName")}
              </div>
              <div className="text-[10px] font-bold tracking-wider text-slate-500 dark:text-slate-400">
                {t(lang, "appSub")}
              </div>
            </div>
          </div>

          <div className="flex items-center gap-2">
            <button
              onClick={() => setTab("wallet")}
              className="rounded-full bg-gradient-to-r from-blue-600 to-teal-600 px-3 py-1.5 text-xs font-extrabold text-white shadow"
            >
              {formatBr(me?.main_balance_minor || 0)}
            </button>
            <button
              onClick={() => setLang((l) => (l === "en" ? "am" : "en"))}
              className="rounded-full bg-slate-100 px-2.5 py-1.5 text-[11px] font-extrabold text-slate-700 dark:bg-slate-800 dark:text-slate-200"
            >
              {lang === "en" ? "አማ" : "EN"}
            </button>
            <button
              onClick={() => setDark((d) => !d)}
              className="rounded-full bg-slate-100 p-1.5 text-slate-700 dark:bg-slate-800 dark:text-slate-200"
            >
              {dark ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
            </button>
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-md px-3.5 pt-4">
        {error && (
          <div className="mb-3 rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs font-semibold text-rose-700 dark:border-rose-900 dark:bg-rose-950/50 dark:text-rose-200">
            {error}
          </div>
        )}

        {me && !me.phone_verified ? (
          <div className="rounded-2xl border border-amber-300 bg-white p-6 text-center shadow-sm dark:border-amber-800 dark:bg-slate-900">
            <h2 className="text-base font-extrabold text-slate-900 dark:text-white">
              {t(lang, "verifyPhoneTitle")}
            </h2>
            <p className="mt-2 text-xs text-slate-600 dark:text-slate-300">
              {t(lang, "verifyPhoneBody")}
            </p>
            <button
              onClick={handleRequestPhone}
              className="mt-4 w-full rounded-xl bg-emerald-600 py-3 text-sm font-bold text-white shadow"
            >
              📱 {t(lang, "verifyPhoneBtn")}
            </button>
            <button
              onClick={loadCore}
              className="mt-2 w-full rounded-xl bg-slate-100 py-2 text-xs font-bold text-slate-700 dark:bg-slate-800 dark:text-slate-200"
            >
              ↻ {t(lang, "refresh")}
            </button>
          </div>
        ) : (
          <>
            {tab === "game" &&
              (selectedRoom ? (
                <RoomDetailView
                  lang={lang}
                  room={selectedRoom}
                  mainBalanceMinor={me?.main_balance_minor || 0}
                  onBack={() => setSelectedRoom(null)}
                  onPurchased={(updatedRoom, newBal) => {
                    setSelectedRoom(updatedRoom);
                    setRooms((prev) =>
                      prev.map((r) => (r.id === updatedRoom.id ? updatedRoom : r))
                    );
                    setMe((prev) =>
                      prev ? { ...prev, main_balance_minor: newBal } : prev
                    );
                  }}
                  onGoToDeposit={(gap) => {
                    setShortfallDeposit(gap);
                    setTab("wallet");
                  }}
                />
              ) : (
                <LobbyView
                  lang={lang}
                  rooms={rooms}
                  onSelectRoom={(r) => setSelectedRoom(r)}
                  onRefresh={loadCore}
                />
              ))}

            {tab === "history" && (
              <HistoryView
                lang={lang}
                history={history}
                onRefresh={() => loadTab("history", me)}
              />
            )}

            {tab === "wallet" && (
              <WalletView
                lang={lang}
                wallet={wallet}
                initialDepositShortfallMinor={shortfallDeposit}
                onRefresh={() => {
                  setShortfallDeposit(null);
                  loadCore();
                  loadTab("wallet", me);
                }}
              />
            )}

            {tab === "profile" && me && (
              <ProfileView
                lang={lang}
                dark={dark}
                me={me}
                onToggleLang={() => setLang((l) => (l === "en" ? "am" : "en"))}
                onToggleDark={() => setDark((d) => !d)}
                onRequestPhone={handleRequestPhone}
              />
            )}

            {tab === "admin" && me?.is_admin && (
              <AdminView
                overview={adminOverview}
                onRefresh={() => {
                  loadCore();
                  loadTab("admin", me);
                }}
              />
            )}
          </>
        )}
      </main>

      <nav className="fixed bottom-0 left-0 right-0 z-30 border-t border-slate-200 bg-white/95 px-2 py-1.5 backdrop-blur dark:border-slate-800 dark:bg-slate-900/95">
        <div className="mx-auto flex max-w-md items-center justify-around gap-1">
          {(
            [
              { key: "game", label: t(lang, "game"), Icon: Gamepad2 },
              { key: "history", label: t(lang, "history"), Icon: HistoryIcon },
              { key: "wallet", label: t(lang, "wallet"), Icon: WalletIcon },
              { key: "profile", label: t(lang, "profile"), Icon: UserIcon },
              ...(me?.is_admin
                ? [{ key: "admin", label: t(lang, "admin"), Icon: Shield }]
                : []),
            ] as Array<{ key: TabKey; label: string; Icon: typeof Gamepad2 }>
          ).map(({ key, label, Icon }) => {
            const active = tab === key;
            return (
              <button
                key={key}
                onClick={() => {
                  setTab(key);
                  if (key === "game") setSelectedRoom(null);
                }}
                className={`flex flex-1 flex-col items-center rounded-xl py-1.5 text-[11px] font-bold transition ${
                  active
                    ? "bg-gradient-to-r from-blue-600 to-teal-500 text-white shadow"
                    : "text-slate-500 dark:text-slate-400"
                }`}
              >
                <Icon className="h-4 w-4" />
                <span className="mt-0.5">{label}</span>
              </button>
            );
          })}
        </div>
      </nav>
    </div>
  );
}
