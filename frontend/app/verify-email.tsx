import { useCallback, useEffect, useState } from "react";
import { View, Text, ScrollView, Pressable } from "react-native";
import { useRouter } from "expo-router";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import Ionicons from "@react-native-vector-icons/ionicons";

import { Button } from "@/src/components/Button";
import { useAuth } from "@/src/auth";
import { OfflineError } from "@/src/api";
import { useTheme, makeStyles, spacing, radius, fonts, fontSize } from "@/src/theme";

/**
 * Confirming an email address happens OUTSIDE this app: the backend emails a
 * link, the person opens it in a browser, and the server marks the account
 * verified. So this screen deliberately has no code to type in. It explains
 * what to do, sends a fresh link, and re-checks when the person comes back --
 * AuthProvider also re-checks whenever the app returns to the foreground, so
 * in practice this screen is usually already up to date on arrival.
 */

/** Long enough to stop repeat taps piling up mail, short enough not to annoy. */
const RESEND_COOLDOWN_SECONDS = 60;

export default function VerifyEmail() {
  const styles = useStyles();
  const { colors } = useTheme();
  const insets = useSafeAreaInsets();
  const router = useRouter();
  const { user, emailVerified, verificationRequired, refreshVerification, resendVerificationEmail } = useAuth();

  const [busy, setBusy] = useState<null | "resend" | "check">(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [cooldown, setCooldown] = useState(0);

  // Arriving here is itself a reason to get a fresh answer.
  useEffect(() => {
    void refreshVerification();
  }, [refreshVerification]);

  useEffect(() => {
    if (cooldown <= 0) return;
    const t = setInterval(() => setCooldown((n) => Math.max(0, n - 1)), 1000);
    return () => clearInterval(t);
  }, [cooldown]);

  const onResend = useCallback(async () => {
    setBusy("resend");
    setError(null);
    setNotice(null);
    try {
      const outcome = await resendVerificationEmail();
      if (outcome === "sent") {
        setNotice(`Sent. Check ${user?.email ?? "your inbox"} for a link from DermaLens AI.`);
        setCooldown(RESEND_COOLDOWN_SECONDS);
      } else if (outcome === "already_verified") {
        setNotice("Your email is already confirmed. You are all set.");
      } else if (outcome === "not_signed_in") {
        setError("Your session has expired. Please sign in again.");
      } else {
        // The server has no mail provider configured -- retrying will not help.
        setError("This server cannot send email right now. Please contact support.");
      }
    } catch (e) {
      setError(
        e instanceof OfflineError
          ? "No internet connection. Connect to the internet and try again."
          : "Could not send the email. Please try again.",
      );
    } finally {
      setBusy(null);
    }
  }, [resendVerificationEmail, user]);

  const onCheck = useCallback(async () => {
    setBusy("check");
    setError(null);
    setNotice(null);
    try {
      // Report on what the server just said. Reading `emailVerified` here would
      // see the value from before this render, and the confirmed branch below
      // takes over on the next one anyway.
      const verified = await refreshVerification();
      if (verified === false) {
        setError("Not confirmed yet. Open the link in the email, then check again.");
      } else if (verified === null) {
        setError("Could not check just now. Check your connection and try again.");
      }
    } finally {
      setBusy(null);
    }
  }, [refreshVerification]);

  const confirmed = emailVerified === true;

  return (
    <View style={styles.root}>
      <View style={[styles.header, { paddingTop: insets.top + spacing.md }]}>
        <Pressable
          style={styles.back}
          onPress={() => (router.canGoBack() ? router.back() : router.replace("/(tabs)"))}
          testID="verify-back"
        >
          <Ionicons name="chevron-back" size={24} color={colors.onSurface} />
        </Pressable>
        <Text style={styles.headerTitle}>Confirm your email</Text>
        <View style={{ width: 40 }} />
      </View>

      <ScrollView
        contentContainerStyle={{ padding: spacing.xl, paddingBottom: insets.bottom + spacing["2xl"] }}
        showsVerticalScrollIndicator={false}
      >
        {confirmed ? (
          <View style={styles.card} testID="verify-confirmed">
            <View style={styles.cardHead}>
              <Ionicons name="checkmark-circle" size={22} color={colors.success} />
              <Text style={styles.cardTitle}>Email confirmed</Text>
            </View>
            <Text style={styles.cardText}>
              {user?.email} is confirmed. Nothing else to do here — AI analysis is available.
            </Text>
            <Button
              label="Done"
              onPress={() => (router.canGoBack() ? router.back() : router.replace("/(tabs)"))}
              style={{ marginTop: spacing.lg }}
              testID="verify-done"
            />
          </View>
        ) : (
          <>
            <View style={styles.card} testID="verify-instructions">
              <View style={styles.cardHead}>
                <Ionicons name="mail-outline" size={20} color={colors.brandPrimary} />
                <Text style={styles.cardTitle}>Check your inbox</Text>
              </View>
              <Text style={styles.cardText}>
                We sent a confirmation link to{" "}
                <Text style={styles.strong}>{user?.email ?? "your email address"}</Text>. Open it to confirm
                the address, then come back here.
              </Text>
              <Text style={styles.fine}>
                The link opens in your browser rather than in the app, so there is no code to type in. It
                expires after a couple of days — send a new one if it has.
              </Text>
              {verificationRequired ? (
                <View style={styles.warnBox} testID="verify-required">
                  <Ionicons name="alert-circle-outline" size={18} color={colors.onWarning} />
                  <Text style={styles.warnText}>
                    AI analysis stays unavailable until this address is confirmed.
                  </Text>
                </View>
              ) : null}
            </View>

            {notice ? (
              <Text style={styles.notice} testID="verify-notice">
                {notice}
              </Text>
            ) : null}
            {error ? (
              <Text style={styles.error} testID="verify-error">
                {error}
              </Text>
            ) : null}

            <Button
              label={cooldown > 0 ? `Resend in ${cooldown}s` : "Resend confirmation email"}
              onPress={onResend}
              loading={busy === "resend"}
              disabled={cooldown > 0 || busy !== null}
              testID="verify-resend"
            />
            <Button
              label="I've confirmed it — check again"
              variant="secondary"
              onPress={onCheck}
              loading={busy === "check"}
              disabled={busy !== null}
              style={{ marginTop: spacing.md }}
              testID="verify-check"
            />

            <Text style={styles.fine}>
              Not seeing it? Look in your spam or junk folder. If the address above is wrong, delete this
              account from Account &amp; Subscription and sign up again with the right one.
            </Text>
          </>
        )}
      </ScrollView>
    </View>
  );
}

const useStyles = makeStyles((colors) => ({
  root: { flex: 1, backgroundColor: colors.surface },
  header: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    paddingHorizontal: spacing.lg,
    paddingBottom: spacing.md,
    borderBottomWidth: 1,
    borderBottomColor: colors.divider,
  },
  back: {
    width: 40,
    height: 40,
    borderRadius: radius.pill,
    alignItems: "center",
    justifyContent: "center",
    backgroundColor: colors.surfaceTertiary,
  },
  headerTitle: { fontFamily: fonts.displaySemi, fontSize: fontSize.lg, color: colors.onSurface },
  card: {
    backgroundColor: colors.surfaceSecondary,
    borderRadius: radius.lg,
    borderWidth: 1,
    borderColor: colors.border,
    padding: spacing.lg,
    marginBottom: spacing.xl,
  },
  cardHead: { flexDirection: "row", alignItems: "center", gap: spacing.sm, marginBottom: spacing.sm },
  cardTitle: { fontFamily: fonts.bodySemi, fontSize: fontSize.base, color: colors.onSurface, flex: 1 },
  cardText: { fontFamily: fonts.body, fontSize: fontSize.base, color: colors.onSurfaceSecondary, lineHeight: 20 },
  strong: { fontFamily: fonts.bodySemi, color: colors.onSurface },
  fine: { fontFamily: fonts.body, fontSize: fontSize.sm, color: colors.muted, lineHeight: 18, marginTop: spacing.md },
  warnBox: {
    flexDirection: "row",
    gap: spacing.sm,
    alignItems: "center",
    marginTop: spacing.md,
    padding: spacing.md,
    borderRadius: radius.md,
    backgroundColor: colors.warning,
  },
  warnText: { flex: 1, fontFamily: fonts.bodyMedium, fontSize: fontSize.sm, color: colors.onWarning, lineHeight: 18 },
  notice: {
    fontFamily: fonts.bodyMedium,
    fontSize: fontSize.base,
    color: colors.success,
    marginBottom: spacing.md,
    lineHeight: 20,
  },
  error: {
    fontFamily: fonts.bodyMedium,
    fontSize: fontSize.base,
    color: colors.error,
    marginBottom: spacing.md,
    lineHeight: 20,
  },
}));
