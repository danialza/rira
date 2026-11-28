export function trackCheckoutEvent(event: string, meta: Record<string, unknown>) {
  console.debug("[analytics]", event, meta);
}
