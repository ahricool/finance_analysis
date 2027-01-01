import { stocksApi, type BusinessProfile } from '@/api/stocks';

type Reader = { code: string; signal: AbortSignal; resolve: (profile?: BusinessProfile) => void; reject: (error: unknown) => void };
let pending: Reader[] = [];

// Coalesce adjacent visible rows, including multiple lots of the same stock.
export function readBusinessProfile(code: string, signal: AbortSignal) {
  return new Promise<BusinessProfile | undefined>((resolve, reject) => {
    if (!pending.length) queueMicrotask(flush);
    pending.push({ code, signal, resolve, reject });
  });
}

function flush() {
  const readers = pending;
  pending = [];
  for (let i = 0; i < readers.length; i += 100) void fetchBatch(readers.slice(i, i + 100));
}

async function fetchBatch(readers: Reader[]) {
  const controller = new AbortController();
  const check = () => {
    if (readers.every(r => r.signal.aborted)) controller.abort();
  };
  for (const reader of readers) reader.signal.addEventListener('abort', check);
  try {
    const codes = [...new Set(readers.filter(r => !r.signal.aborted).map(r => r.code))];
    const rows = codes.length ? await stocksApi.businessProfiles(codes, controller.signal) : [];
    const profiles = new Map(rows.map(row => [row.code, row]));
    for (const reader of readers) reader.resolve(profiles.get(reader.code));
  } catch (error) {
    for (const reader of readers) reader.reject(error);
  } finally {
    for (const reader of readers) reader.signal.removeEventListener('abort', check);
  }
}
