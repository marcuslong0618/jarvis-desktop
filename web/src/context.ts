import { createContext, useContext } from "react";
import type { ApiClient } from "./api/client";
import type { Health } from "./api/types";

export type ToastKind = "ok" | "error" | "info";

export interface AppContextValue {
  client: ApiClient;
  health: Health | null;
  refreshHealth: () => void;
  notify: (kind: ToastKind, message: string) => void;
  signOut: () => void;
}

export const AppContext = createContext<AppContextValue | null>(null);

export function useApp(): AppContextValue {
  const value = useContext(AppContext);
  if (!value) throw new Error("useApp() 必须在 <AppContext.Provider> 内使用");
  return value;
}
