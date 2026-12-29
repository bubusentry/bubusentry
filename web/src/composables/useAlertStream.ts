import { onUnmounted, ref } from 'vue';
import { getBaseURL } from '/@/utils/baseUrl';
import { Session } from '/@/utils/storage';

export type StreamStatus = 'connecting' | 'connected' | 'degraded' | 'reconnecting' | 'disconnected';
export type StreamTransport = 'redis' | 'local' | 'degraded' | 'unknown';

export interface AlertStreamEvent {
	id: string;
	type: string;
	workspace_id: number;
	timestamp: number;
	data: Record<string, any>;
}

/** Play a clean synthesized two-tone SRE alert chime via Web Audio API (no external mp3 required). */
export function playAlertChime() {
	try {
		const AudioCtx = window.AudioContext || (window as any).webkitAudioContext;
		if (!AudioCtx) return;
		const ctx = new AudioCtx();
		const now = ctx.currentTime;
		const playTone = (freq: number, startOffset: number, duration: number) => {
			const osc = ctx.createOscillator();
			const gain = ctx.createGain();
			osc.type = 'triangle';
			osc.frequency.setValueAtTime(freq, now + startOffset);
			gain.gain.setValueAtTime(0.001, now + startOffset);
			gain.gain.exponentialRampToValueAtTime(0.18, now + startOffset + 0.02);
			gain.gain.exponentialRampToValueAtTime(0.001, now + startOffset + duration);
			osc.connect(gain);
			gain.connect(ctx.destination);
			osc.start(now + startOffset);
			osc.stop(now + startOffset + duration + 0.02);
		};
		playTone(880, 0, 0.16);
		playTone(1174.66, 0.18, 0.22);
		setTimeout(() => ctx.close().catch(() => {}), 600);
	} catch {
		// Browser autoplay policy may block until user interacts
	}
}

/**
 * Fetch-based SSE client carrying JWT Authorization & X-Workspace-Id headers
 * with exponential backoff reconnect, transport degradation visibility (`degraded`),
 * degraded-mode snapshot polling, and automatic resync on recovery (R09).
 */
export function useAlertStream(options: {
	onEvent: (event: AlertStreamEvent) => void;
	onReconnect?: () => void;
}) {
	const status = ref<StreamStatus>('disconnected');
	const transport = ref<StreamTransport>('unknown');
	const lastSyncedAt = ref<number | null>(null);
	let abortController: AbortController | null = null;
	let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
	let degradedPollTimer: ReturnType<typeof setInterval> | null = null;
	let activeWorkspaceId: number | null = null;
	let lastSeenSeq: number | null = null;
	let retryDelayMs = 1000;
	let hadConnectedBefore = false;
	let stopped = false;

	function stopDegradedPolling() {
		if (degradedPollTimer) {
			clearInterval(degradedPollTimer);
			degradedPollTimer = null;
		}
	}

	function startDegradedPolling(wsId: number) {
		if (degradedPollTimer) return;
		degradedPollTimer = setInterval(() => {
			if (!stopped && activeWorkspaceId === wsId && options.onReconnect) {
				options.onReconnect();
				lastSyncedAt.value = Date.now();
			}
		}, 10000);
	}

	function disconnect() {
		stopped = true;
		stopDegradedPolling();
		if (reconnectTimer) {
			clearTimeout(reconnectTimer);
			reconnectTimer = null;
		}
		if (abortController) {
			abortController.abort();
			abortController = null;
		}
		status.value = 'disconnected';
		transport.value = 'unknown';
	}

	async function startStream(workspaceId: number) {
		stopDegradedPolling();
		if (reconnectTimer) {
			clearTimeout(reconnectTimer);
			reconnectTimer = null;
		}
		if (abortController) {
			abortController.abort();
		}
		stopped = false;
		activeWorkspaceId = workspaceId;
		status.value = hadConnectedBefore ? 'reconnecting' : 'connecting';

		const controller = new AbortController();
		abortController = controller;

		const token = Session.get('token');
		if (!token) {
			status.value = 'disconnected';
			return;
		}

		const url = getBaseURL('/api/v1/alerts/stream/');
		try {
			const response = await fetch(url, {
				method: 'GET',
				headers: {
					Accept: 'text/event-stream',
					Authorization: `JWT ${token}`,
					'X-Workspace-Id': String(workspaceId),
				},
				signal: controller.signal,
			});

			if (!response.ok || !response.body) {
				throw new Error(`SSE HTTP ${response.status}`);
			}

			const isReconnect = hadConnectedBefore;
			hadConnectedBefore = true;
			retryDelayMs = 1000;
			status.value = 'connected';
			lastSyncedAt.value = Date.now();
			if (isReconnect && options.onReconnect) {
				options.onReconnect();
			}

			const reader = response.body.getReader();
			const decoder = new TextDecoder('utf-8');
			let buffer = '';

			while (!stopped) {
				const { done, value } = await reader.read();
				if (done) break;
				buffer += decoder.decode(value, { stream: true });

				const frames = buffer.split('\n\n');
				buffer = frames.pop() || '';

				for (const frame of frames) {
					const lines = frame.split('\n');
					let eventName = 'message';
					const dataLines: string[] = [];
					for (const line of lines) {
						if (!line || line.startsWith(':')) continue;
						if (line.startsWith('event:')) {
							eventName = line.slice(6).trim();
						} else if (line.startsWith('data:')) {
							dataLines.push(line.slice(5).trim());
						}
					}
					if (dataLines.length === 0) continue;
					try {
						const parsed = JSON.parse(dataLines.join('\n')) as any;
						if (eventName === 'connected') {
							transport.value = (parsed?.transport as StreamTransport) || 'unknown';
							const latestSeq = Number(parsed?.latest_seq ?? 0);
							const seqGap = lastSeenSeq !== null && latestSeq > lastSeenSeq;
							if (lastSeenSeq === null || latestSeq > lastSeenSeq) {
								lastSeenSeq = latestSeq;
							}
							if (parsed?.degraded) {
								status.value = 'degraded';
								startDegradedPolling(workspaceId);
							} else {
								status.value = 'connected';
								stopDegradedPolling();
								lastSyncedAt.value = Date.now();
							}
							if ((parsed?.resync_required || seqGap) && options.onReconnect) {
								options.onReconnect();
							}
							continue;
						}
						if (eventName === 'heartbeat') {
							const latestSeq = Number(parsed?.latest_seq ?? 0);
							if (lastSeenSeq !== null && latestSeq > lastSeenSeq) {
								lastSeenSeq = latestSeq;
								lastSyncedAt.value = Date.now();
								if (options.onReconnect) options.onReconnect();
							} else if (lastSeenSeq === null) {
								lastSeenSeq = latestSeq;
							}
							continue;
						}
						if (eventName === 'transport_degraded') {
							transport.value = 'degraded';
							status.value = 'degraded';
							startDegradedPolling(workspaceId);
							continue;
						}
						if (eventName === 'resync_required') {
							const latestSeq = Number(parsed?.latest_seq ?? parsed?.data?.latest_seq ?? 0);
							if (lastSeenSeq === null || latestSeq > lastSeenSeq) {
								lastSeenSeq = latestSeq;
							}
							status.value = 'connected';
							stopDegradedPolling();
							lastSyncedAt.value = Date.now();
							if (options.onReconnect) {
								options.onReconnect();
							}
							continue;
						}
						// Drop events belonging to a different workspace
						if (parsed?.workspace_id && Number(parsed.workspace_id) !== workspaceId) {
							continue;
						}
						const evSeq = Number(parsed?.seq ?? 0);
						if (evSeq > 0) {
							if (lastSeenSeq !== null && evSeq > lastSeenSeq + 1) {
								// Missed one or more events (including seq 1 when connected at seq 0, #09)
								lastSeenSeq = evSeq;
								lastSyncedAt.value = Date.now();
								if (options.onReconnect) options.onReconnect();
								continue;
							}
							if (lastSeenSeq !== null && evSeq <= lastSeenSeq) {
								// Duplicate or out-of-order frame: trigger resync & avoid stale overwrite (#09)
								if (options.onReconnect) options.onReconnect();
								continue;
							}
							lastSeenSeq = evSeq;
						}
						lastSyncedAt.value = Date.now();
						options.onEvent(parsed as AlertStreamEvent);
					} catch {
						// Ignore malformed frame
					}
				}
			}

			if (!stopped && activeWorkspaceId === workspaceId) {
				scheduleReconnect(workspaceId);
			}
		} catch (err: any) {
			if (stopped || err?.name === 'AbortError') return;
			scheduleReconnect(workspaceId);
		}
	}

	function scheduleReconnect(workspaceId: number) {
		status.value = 'reconnecting';
		const delay = retryDelayMs;
		retryDelayMs = Math.min(retryDelayMs * 2, 15000);
		reconnectTimer = setTimeout(() => {
			if (!stopped && activeWorkspaceId === workspaceId) {
				startStream(workspaceId);
			}
		}, delay);
	}

	function connect(workspaceId: number) {
		hadConnectedBefore = false;
		lastSeenSeq = null;
		retryDelayMs = 1000;
		startStream(workspaceId);
	}

	onUnmounted(() => {
		disconnect();
	});

	return {
		status,
		transport,
		lastSyncedAt,
		connect,
		disconnect,
	};
}
