import { create } from "zustand";
import { persist } from "zustand/middleware";

interface Session {
  access: string | null;
  refresh: string | null;
  set: (t: { access_token: string; refresh_token: string }) => void;
  clear: () => void;
}
// The short-lived access token stays in memory. Only the rotating refresh token is persisted; replaying an old one
// revokes the whole session server-side.
export const useSession = create<Session>()(
  persist(
    (set) => ({
      access: null,
      refresh: null,
      set: (t) => set({ access: t.access_token, refresh: t.refresh_token }),
      clear: () => set({ access: null, refresh: null }),
    }),
    { name: "eiaop-session", partialize: (s) => ({ refresh: s.refresh }) },
  ),
);

type Theme = "system" | "light" | "dark";
interface Ui { theme: Theme; setTheme: (t: Theme) => void }
export const applyTheme = (t: Theme) =>
  document.documentElement.classList.toggle("dark", t === "dark" || (t === "system" && matchMedia("(prefers-color-scheme: dark)").matches));
export const useUi = create<Ui>()(
  persist((set) => ({ theme: "system", setTheme: (theme) => { applyTheme(theme); set({ theme }); } }), { name: "eiaop-ui" }),
);
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => applyTheme(useUi.getState().theme));
