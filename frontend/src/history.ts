import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";

import { storage } from "@/src/utils/storage";
import type { HistoryItem } from "@/src/types";

const HISTORY_KEY = "diagnosis_history";
export const historyQueryKey = ["history"];

export async function readHistory(): Promise<HistoryItem[]> {
  const raw = await storage.getItem<string>(HISTORY_KEY, "");
  if (!raw) return [];
  try {
    const parsed = JSON.parse(raw) as HistoryItem[];
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

export async function writeHistory(items: HistoryItem[]): Promise<void> {
  await storage.setItem(HISTORY_KEY, JSON.stringify(items));
}

/**
 * Every change to the history is a read-modify-write of one stored list. Two
 * changes that overlap both read the same list, and the second write silently
 * discards the first — a whole scan result lost. That happened in testing when
 * two analyses finished close together. Running every change through this
 * queue makes each one read the list only after the previous one has written
 * it. The queue survives the calling screen unmounting, so a result that
 * arrives after the user has navigated away is still saved.
 */
let writeQueue: Promise<unknown> = Promise.resolve();

function serialized<T>(change: () => Promise<T>): Promise<T> {
  const run = writeQueue.then(change, change);
  // Keep the queue alive after a failed change; the caller still sees its error.
  writeQueue = run.catch(() => undefined);
  return run;
}

export function useHistory() {
  return useQuery({ queryKey: historyQueryKey, queryFn: readHistory });
}

export function useAddHistory() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (item: HistoryItem) =>
      serialized(async () => {
        const items = await readHistory();
        const next = [item, ...items];
        await writeHistory(next);
        return next;
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: historyQueryKey }),
  });
}

export function useUpdateHistory() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (item: HistoryItem) =>
      serialized(async () => {
        const items = await readHistory();
        const next = items.map((i) => (i.id === item.id ? item : i));
        await writeHistory(next);
        return next;
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: historyQueryKey }),
  });
}

export function useClearHistory() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () =>
      serialized(async () => {
        await writeHistory([]);
        return [];
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: historyQueryKey }),
  });
}

export function useSetNote() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, note }: { id: string; note: string }) =>
      serialized(async () => {
        const items = await readHistory();
        const next = items.map((i) => (i.id === id ? { ...i, note } : i));
        await writeHistory(next);
        return next;
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: historyQueryKey }),
  });
}

export function useDeleteHistory() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) =>
      serialized(async () => {
        const items = await readHistory();
        const next = items.filter((i) => i.id !== id);
        await writeHistory(next);
        return next;
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: historyQueryKey }),
  });
}
