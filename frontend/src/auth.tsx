import React, { createContext, useContext, useEffect, useState, useCallback } from "react";
import { AppState } from "react-native";

import {
  localDeleteAccount,
  localGetSession,
  localSignIn,
  localSignOut,
  localSignUp,
  localUpsertAccount,
  localVerify,
} from "@/src/localAuth";
import {
  OfflineError,
  type ResendOutcome,
  clearToken,
  resendVerification,
  serverDeleteAccount,
  serverEmailExists,
  serverLogin,
  serverMe,
  serverSignUp,
  serverUsage,
  setToken,
  tokenIsValid,
} from "@/src/api";
import { clearUserData } from "@/src/localData";
import type { AuthUser } from "@/src/types";

interface AuthContextValue {
  ready: boolean;
  user: AuthUser | null;
  /** A local session exists but the app has no valid backend token yet. */
  needsReconnect: boolean;
  signIn: (email: string, password: string) => Promise<void>;
  signUp: (fullName: string, email: string, password: string) => Promise<void>;
  /** Re-authenticates an existing local session so AI analysis works again. */
  reconnect: (password: string) => Promise<void>;
  signOut: () => Promise<void>;
  /**
   * Permanently deletes the account on the server and every trace of it on
   * this phone, then signs out. Re-authenticates with the password first.
   */
  deleteAccount: (password: string) => Promise<void>;

  // --- Email verification -------------------------------------------------
  // The backend verifies by emailing a link, so the person leaves the app to
  // confirm and comes back. The app's job is to explain that, offer a fresh
  // email, and notice when it has been done.
  /**
   * Whether the server considers this address confirmed. `null` means not
   * known — offline, or no server account yet. Never treat null as unverified:
   * prompting someone who is merely offline is worse than staying quiet.
   */
  emailVerified: boolean | null;
  /** True only when the server says it will refuse analyses until confirmed. */
  verificationRequired: boolean;
  /** True when there is something the user actually needs to act on. */
  needsEmailVerification: boolean;
  /**
   * Re-reads verification state from the server. Cheap and safe to call often.
   * Resolves to what the server said — `null` when it could not be reached — so
   * a caller that just asked can report the answer without re-reading state
   * that has not re-rendered yet.
   */
  refreshVerification: () => Promise<boolean | null>;
  /** Sends a fresh confirmation link. Throws OfflineError when unreachable. */
  resendVerificationEmail: () => Promise<ResendOutcome>;
}

const WRONG_PASSWORD_ON_SERVER =
  "This email is registered with a different password. Use that password or reset it.";
const BAD_CREDENTIALS = "Email or password is incorrect.";

const AuthContext = createContext<AuthContextValue | undefined>(undefined);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [ready, setReady] = useState(false);
  const [user, setUser] = useState<AuthUser | null>(null);
  const [needsReconnect, setNeedsReconnect] = useState(false);
  const [emailVerified, setEmailVerified] = useState<boolean | null>(null);
  const [verificationRequired, setVerificationRequired] = useState(false);

  /**
   * Reads both halves of the question: whether this address is confirmed
   * (/auth/me) and whether the server actually enforces it (/billing/usage,
   * which already reports the flag). Either call returning null means we could
   * not find out, so the previous answer is kept rather than guessing.
   */
  const refreshVerification = useCallback(async (): Promise<boolean | null> => {
    const [me, usage] = await Promise.all([serverMe(), serverUsage()]);
    if (usage) setVerificationRequired(usage.emailVerificationRequired);
    if (!me) return null;
    setEmailVerified(me.emailVerified);
    return me.emailVerified;
  }, []);

  useEffect(() => {
    (async () => {
      let session: AuthUser | null = null;
      try {
        session = await localGetSession();
      } catch {
        session = null;
      }
      setUser(session);
      if (session) {
        const valid = await tokenIsValid();
        setNeedsReconnect(!valid);
        if (valid) await refreshVerification();
      }
      setReady(true);
    })();
  }, [refreshVerification]);

  // The link is opened outside the app, so coming back is exactly when the
  // answer is most likely to have changed.
  useEffect(() => {
    const sub = AppState.addEventListener("change", (state) => {
      if (state === "active" && user && !needsReconnect) void refreshVerification();
    });
    return () => sub.remove();
  }, [user, needsReconnect, refreshVerification]);

  /**
   * Called on every path that has just obtained a working token. `verified`
   * comes straight from the login/signup response when the server sent it, so
   * the prompt is right immediately; the refresh then fills in whether the
   * server enforces verification at all.
   */
  const adoptSession = useCallback(
    (verified?: boolean) => {
      setNeedsReconnect(false);
      if (typeof verified === "boolean") setEmailVerified(verified);
      void refreshVerification();
    },
    [refreshVerification],
  );

  /**
   * Signs in against the backend first, so accounts created on the server or
   * on another phone work. A legacy local-only account (older builds had no
   * server) is migrated by registering it with the same credentials.
   */
  const signIn = useCallback(async (email: string, password: string) => {
    try {
      const res = await serverLogin(email, password);
      if (res.status === 200 && res.token) {
        await setToken(res.token);
        setUser(await localUpsertAccount(res.fullName ?? "", email, password));
        adoptSession(res.emailVerified);
        return;
      }

      // Not on the server — migrate the local account if the password matches.
      const local = await localVerify(email, password);
      if (!local) {
        // No local account either: say which of the two problems it is.
        if (await serverEmailExists(email)) throw new Error(WRONG_PASSWORD_ON_SERVER);
        throw new Error(BAD_CREDENTIALS);
      }

      const signup = await serverSignUp(local.full_name, email, password);
      if (signup.token) {
        await setToken(signup.token);
        setUser(await localUpsertAccount(local.full_name, email, password));
        adoptSession(signup.emailVerified);
        return;
      }
      if (signup.status === 409) throw new Error(WRONG_PASSWORD_ON_SERVER);
      throw new Error(BAD_CREDENTIALS);
    } catch (e) {
      if (!(e instanceof OfflineError)) throw e;
      // Offline: local sign-in only. AI analysis stays disabled until online.
      setUser(await localSignIn(email, password));
      setNeedsReconnect(true);
    }
  }, [adoptSession]);

  const signUp = useCallback(async (fullName: string, email: string, password: string) => {
    const account = await localSignUp(fullName, email, password);
    setUser(account);
    try {
      const res = await serverSignUp(fullName, account.email, password);
      if (res.token) {
        await setToken(res.token);
        adoptSession(res.emailVerified);
        return;
      }
      if (res.status === 409) {
        const login = await serverLogin(account.email, password);
        if (login.token) {
          await setToken(login.token);
          adoptSession(login.emailVerified);
          return;
        }
      }
      setNeedsReconnect(true);
    } catch {
      setNeedsReconnect(true); // offline
    }
  }, [adoptSession]);

  const reconnect = useCallback(
    async (password: string) => {
      if (!user) return;
      try {
        const res = await serverLogin(user.email, password);
        if (res.status === 200 && res.token) {
          await setToken(res.token);
          setUser(await localUpsertAccount(res.fullName ?? user.full_name, user.email, password));
          adoptSession(res.emailVerified);
          return;
        }

        const local = await localVerify(user.email, password);
        if (!local) throw new Error("That password is incorrect.");

        const signup = await serverSignUp(local.full_name, user.email, password);
        if (signup.token) {
          await setToken(signup.token);
          adoptSession(signup.emailVerified);
          return;
        }
        if (signup.status === 409) throw new Error(WRONG_PASSWORD_ON_SERVER);
        throw new Error("Could not enable AI analysis. Please try again.");
      } catch (e) {
        if (e instanceof OfflineError) {
          throw new Error("No internet connection. Connect to the internet and try again.");
        }
        throw e;
      }
    },
    [user, adoptSession],
  );

  const signOut = useCallback(async () => {
    await localSignOut();
    await clearToken();
    setNeedsReconnect(false);
    setEmailVerified(null);
    setUser(null);
  }, []);

  const deleteAccount = useCallback(
    async (password: string) => {
      if (!user) throw new Error("You are not signed in.");
      if (!password) throw new Error("Enter your password to confirm.");

      // 1. Server first — if that fails nothing on the phone is touched.
      let res;
      try {
        res = await serverDeleteAccount(user.email, password);
      } catch (e) {
        if (e instanceof OfflineError) {
          throw new Error("No internet connection. Connect to the internet to delete your account.");
        }
        throw e;
      }
      if (res.status === 401) throw new Error("That password is incorrect.");
      if (res.status === 429) throw new Error(res.detail ?? "Too many attempts. Please try again later.");
      if (res.status === 404) {
        // Never mirrored to the server (legacy local-only account) — still
        // require the password so nobody can wipe a phone they picked up.
        const local = await localVerify(user.email, password);
        if (!local) throw new Error("That password is incorrect.");
      } else if (res.status !== 200) {
        throw new Error(res.detail ?? "Your account could not be deleted. Please try again.");
      }

      // 2. Then this phone: scans, photos, reports, token, account record, session.
      await clearUserData();
      await localDeleteAccount(user.email);
      setNeedsReconnect(false);
      setEmailVerified(null);
      setUser(null);
    },
    [user],
  );

  const resendVerificationEmail = useCallback(async (): Promise<ResendOutcome> => {
    const outcome = await resendVerification();
    // The server only tells us this when it checked the account, so believe it
    // and clear the prompt without waiting for the next refresh.
    if (outcome === "already_verified") setEmailVerified(true);
    return outcome;
  }, []);

  // Only prompt when the server both enforces verification AND has told us this
  // address is unconfirmed. `null` (offline / unknown) deliberately stays quiet.
  const needsEmailVerification = verificationRequired && emailVerified === false;

  return (
    <AuthContext.Provider
      value={{
        ready,
        user,
        needsReconnect,
        signIn,
        signUp,
        reconnect,
        signOut,
        deleteAccount,
        emailVerified,
        verificationRequired,
        needsEmailVerification,
        refreshVerification,
        resendVerificationEmail,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used within AuthProvider");
  return ctx;
}
