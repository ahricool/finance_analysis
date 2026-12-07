import { API_BASE_URL } from '@/utils/constants';
import { redirectToLogin } from './index';
import type { NotificationList, NotificationQuery } from './notifications';
import { toCamelCase } from './utils';

export function openNotificationStream(query: NotificationQuery, receive: (page: NotificationList) => void,
  status: (value: string) => void) {
  const url = new URL(API_BASE_URL + '/api/v1/notifications/events', location.origin);
  for (const [key, value] of Object.entries(query)) {
    if (value !== undefined) {
      for (const part of Array.isArray(value) ? value : [value]) url.searchParams.append(key, String(part));
    }
  }
  let socket: WebSocket | undefined;
  let events: EventSource | undefined;
  let timeout: ReturnType<typeof setTimeout>;
  let closed = false;

  function accept(raw: string, transport: string) {
    if (closed) return;
    const page = toCamelCase<NotificationList>(JSON.parse(raw));
    receive(page);
    status(transport + ' 已连接');
  }
  function closeSocket() {
    clearTimeout(timeout);
    if (socket) {
      socket.onclose = socket.onerror = socket.onmessage = null;
      socket.close();
      socket = undefined;
    }
  }
  function fallback() {
    closeSocket();
    if (closed || events) return;
    status('SSE 连接中');
    events = new EventSource(url, { withCredentials: true });
    events.onmessage = event => accept(event.data, 'SSE');
    events.onerror = () => status('SSE 重连中');
  }
  const wsUrl = new URL(url);
  wsUrl.pathname = wsUrl.pathname.replace(/events$/, 'ws');
  wsUrl.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
  status('WS 连接中');
  try {
    socket = new WebSocket(wsUrl);
    timeout = setTimeout(fallback, 25_000);
    socket.onmessage = event => {
      clearTimeout(timeout);
      timeout = setTimeout(fallback, 35_000);
      accept(event.data, 'WS');
    };
    socket.onclose = event => {
      if (event.code === 4401) { closeSocket(); redirectToLogin(); }
      else fallback();
    };
    socket.onerror = fallback;
  } catch { fallback(); }

  return () => { closed = true; closeSocket(); events?.close(); };
}
