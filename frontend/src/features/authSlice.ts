import { createSlice } from "@reduxjs/toolkit";
import type { PayloadAction } from "@reduxjs/toolkit";
import { clearAccessToken, setAccessToken } from "../services/apiConfig";

export type AuthUser = {
  id?: number;
  username?: string;
  role?: string;
  is_superuser?: boolean;
  is_staff?: boolean;
  [key: string]: unknown;
};

type AuthState = {
  accessToken: string | null;
  isAuthenticated: boolean;
  // False until the startup bootstrap (restoreSession) has tried to
  // re-mint the in-memory access token from the httpOnly refresh
  // cookie; route guards show a loader instead of bouncing to /login.
  sessionRestored: boolean;
  currentUser: AuthUser | null;
};

// Try to restore stored user info
let storedUser: AuthUser | null = null;
try {
  const raw = localStorage.getItem("mohaseb_user");
  if (raw) storedUser = JSON.parse(raw) as AuthUser;
} catch {
  /* Stored user info is a convenience only. */
}

const initialState: AuthState = {
  // The access token lives only in the in-memory store (services/
  // apiConfig); it is intentionally NOT restored from any persistent
  // storage at store creation — the bootstrap fills it in.
  accessToken: null,
  isAuthenticated: false,
  sessionRestored: false,
  currentUser: storedUser, // { id, username, role, is_superuser, is_staff, ... }
};

const authSlice = createSlice({
  name: "auth",
  initialState,
  reducers: {
    setTokens: (state, action: PayloadAction<{ access: string }>) => {
      const { access } = action.payload;
      // Memory only (issue #38): neither the access token nor the
      // refresh token is written to JS-readable storage; the refresh
      // token stays in the backend's httpOnly cookie.
      setAccessToken(access);
      state.accessToken = access;
      state.isAuthenticated = true;
    },
    sessionRestored: (state, action: PayloadAction<string | null>) => {
      state.sessionRestored = true;
      state.accessToken = action.payload;
      state.isAuthenticated = !!action.payload;
    },
    setCurrentUser: (state, action: PayloadAction<AuthUser | null>) => {
      state.currentUser = action.payload;
      localStorage.setItem("mohaseb_user", JSON.stringify(action.payload));
    },
    logout: (state) => {
      clearAccessToken();
      localStorage.removeItem("mohaseb_user");
      state.accessToken = null;
      state.isAuthenticated = false;
      state.currentUser = null;
    },
  },
});

export const { setTokens, sessionRestored, setCurrentUser, logout } =
  authSlice.actions;
export default authSlice.reducer;
