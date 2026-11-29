import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import {
  authTokenStorageKey, getAuthToken, getCurrentUser, login as apiLogin,
  logout as clearStoredToken, type CurrentUser,
} from "../services/api";

interface AuthContextValue {
  user: CurrentUser | null;
  token: string | null;
  loading: boolean;
  isAuthenticated: boolean;
  login: (email: string, password: string) => Promise<void>;
  logout: () => void;
  refreshUser: () => Promise<void>;
  hasRole: (roles: string[]) => boolean;
}

const AuthContext = createContext<AuthContextValue | undefined>(undefined);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [session, setSession] = useState<{ user: CurrentUser; token: string } | null>(null);
  const user = session?.user ?? null;
  const [loading, setLoading] = useState(true);

  const refreshUser = useCallback(async () => {
    const token = getAuthToken();
    try {
      const { user } = await getCurrentUser(token);
      if (token === getAuthToken()) setSession(user ? { user, token } : null);
    } catch {
      if (token === getAuthToken()) {
        clearStoredToken();
        setSession(null);
      }
    } finally {
      if (token === getAuthToken() || !getAuthToken()) setLoading(false);
    }
  }, []);

  useEffect(() => {
    function syncSession(event: StorageEvent) {
      if (event.storageArea !== localStorage || (event.key !== authTokenStorageKey && event.key !== null)) return;
      setSession(null);
      setLoading(true);
      void refreshUser();
    }
    window.addEventListener("storage", syncSession);
    void refreshUser();
    return () => window.removeEventListener("storage", syncSession);
  }, [refreshUser]);

  const login = useCallback(async (email: string, password: string) => {
    const { user, token } = await apiLogin(email, password);
    setSession({ user, token });
    setLoading(false);
  }, []);

  const logout = useCallback(() => {
    clearStoredToken();
    setSession(null);
    setLoading(false);
  }, []);

  const hasRole = useCallback((roles: string[]) => {
    return Boolean(user && roles.includes(user.role));
  }, [user]);

  const value = useMemo<AuthContextValue>(() => ({
    user,
    token: session?.token ?? null,
    loading,
    isAuthenticated: Boolean(user),
    login,
    logout,
    refreshUser,
    hasRole,
  }), [user, session, loading, login, logout, refreshUser, hasRole]);

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth() {
  const context = useContext(AuthContext);
  if (!context) {
    throw new Error("useAuth must be used within AuthProvider");
  }
  return context;
}
