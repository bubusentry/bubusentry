import { onActivated, onBeforeUnmount, onDeactivated, onMounted, ref } from 'vue';

export interface WorkbenchShortcutHandlers {
	onFocusSearch: () => void;
	onToggleHelp: () => void;
	onAck?: () => void;
	onResolve?: () => void;
	onSnooze?: () => void;
	isHelpOpen?: () => boolean;
	isBlocked?: () => boolean;
}

export function isEditableEventTarget(target: EventTarget | null): boolean {
	if (!target || typeof target !== 'object') return false;
	const el = target as HTMLElement;
	const tag = (el.tagName || '').toUpperCase();
	if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return true;
	if (el.isContentEditable) return true;
	if (typeof el.closest === 'function') {
		if (el.closest('input, textarea, select, [contenteditable="true"], .el-input, .el-textarea, .el-select')) {
			return true;
		}
	}
	return false;
}

function isDomElementVisible(el: HTMLElement | null): boolean {
	if (!el) return true;
	const computed = typeof window !== 'undefined' ? window.getComputedStyle?.(el) : null;
	if (computed && (computed.display === 'none' || computed.visibility === 'hidden')) return false;
	if (el.style && (el.style.display === 'none' || el.style.visibility === 'hidden')) return false;
	return true;
}

export function hasBlockingModalOpen(): boolean {
	if (typeof document === 'undefined' || typeof document.querySelectorAll !== 'function') return false;
	// Block shortcuts whenever a modal dialog, message box, or secondary drawer (non-focus detail drawer) is visible
	const selectors = '.el-overlay-dialog, .el-overlay-message-box, .el-drawer:not(.ah-focus-drawer)';
	const nodes = document.querySelectorAll(selectors);
	for (const node of Array.from(nodes)) {
		const el = node as HTMLElement;
		const overlay = el.closest?.('.el-overlay') as HTMLElement | null;
		if (overlay && !isDomElementVisible(overlay)) continue;
		if (!isDomElementVisible(el)) continue;
		return true;
	}
	return false;
}

export function shouldIgnoreWorkbenchShortcut(
	event: KeyboardEvent,
	allowWhenHelpOpen = false,
	isBlocked?: () => boolean
): boolean {
	if (event.isComposing || event.defaultPrevented) return true;
	if (event.ctrlKey || event.metaKey || event.altKey) return true;
	if (isEditableEventTarget(event.target)) return true;
	if (isBlocked?.()) return true;
	if (!allowWhenHelpOpen && hasBlockingModalOpen()) return true;
	return false;
}

export function useWorkbenchShortcuts(handlers: WorkbenchShortcutHandlers) {
	const active = ref(false);

	function handleKeydown(event: KeyboardEvent) {
		if (!active.value) return;
		const key = event.key;
		const isQuestionMark = key === '?' || (key === '/' && event.shiftKey);

		if (isQuestionMark) {
			const helpOpen = Boolean(handlers.isHelpOpen?.());
			if (shouldIgnoreWorkbenchShortcut(event, helpOpen, handlers.isBlocked)) return;
			event.preventDefault();
			handlers.onToggleHelp();
			return;
		}

		if (shouldIgnoreWorkbenchShortcut(event, false, handlers.isBlocked)) return;

		if (key === '/') {
			event.preventDefault();
			handlers.onFocusSearch();
			return;
		}

		const lower = key.toLowerCase();
		if (lower === 'a' && handlers.onAck) {
			event.preventDefault();
			handlers.onAck();
		} else if (lower === 'r' && handlers.onResolve) {
			event.preventDefault();
			handlers.onResolve();
		} else if (lower === 's' && handlers.onSnooze) {
			event.preventDefault();
			handlers.onSnooze();
		}
	}

	function attach() {
		if (active.value || typeof window === 'undefined') return;
		active.value = true;
		window.addEventListener('keydown', handleKeydown);
	}

	function detach() {
		if (!active.value || typeof window === 'undefined') return;
		active.value = false;
		window.removeEventListener('keydown', handleKeydown);
	}

	onMounted(attach);
	onActivated(attach);
	onDeactivated(detach);
	onBeforeUnmount(detach);

	return { active, attach, detach, handleKeydown };
}
