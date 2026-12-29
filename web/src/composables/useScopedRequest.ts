/**
 * Shared request-generation and scope-switch guard for async frontend views.
 *
 * Prevents out-of-order responses or workspace/entity switches from overwriting
 * active UI state or clearing another request's loading indicator.
 */
export interface ScopedRequestToken<TScope = string | number | null | undefined> {
	readonly gen: number;
	readonly scope: TScope;
}

export interface ScopedRequestGuard<TScope = string | number | null | undefined> {
	/** Start a new request generation bound to the current scope value. */
	begin(): ScopedRequestToken<TScope>;
	/** Return true only when no newer request started and the scope has not changed. */
	isCurrent(token: ScopedRequestToken<TScope>): boolean;
	/** Invalidate all in-flight requests (e.g., on workspace switch or dialog close). */
	invalidate(): void;
	/** Read the current monotonic generation counter (for diagnostics/testing). */
	currentGen(): number;
}

export function useScopedRequest<TScope = string | number | null | undefined>(
	getScope: () => TScope = () => undefined as TScope
): ScopedRequestGuard<TScope> {
	let gen = 0;

	function begin(): ScopedRequestToken<TScope> {
		gen += 1;
		return {
			gen,
			scope: getScope(),
		};
	}

	function isCurrent(token: ScopedRequestToken<TScope>): boolean {
		return token.gen === gen && Object.is(getScope(), token.scope);
	}

	function invalidate(): void {
		gen += 1;
	}

	function currentGen(): number {
		return gen;
	}

	return {
		begin,
		isCurrent,
		invalidate,
		currentGen,
	};
}
