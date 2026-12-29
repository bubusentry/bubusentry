import 'vue';

declare module 'vue' {
	interface ComponentCustomProperties {
		$ui: (zh: string, enFallback?: string) => string;
	}
}
