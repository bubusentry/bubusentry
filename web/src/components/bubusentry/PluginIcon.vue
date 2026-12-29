<script setup lang="ts">
withDefaults(
	defineProps<{
		iconKey?: string;
		size?: number;
	}>(),
	{
		iconKey: 'webhook',
		size: 22,
	}
);
</script>

<template>
	<!-- Generic semantic icon dictionary (strictly display-only, zero vendor branching) -->
	<svg
		v-if="iconKey === 'radar'"
		viewBox="0 0 24 24"
		:width="size"
		:height="size"
		fill="none"
		stroke="currentColor"
		stroke-width="2"
		stroke-linecap="round"
		stroke-linejoin="round"
	>
		<path d="M12 2c.5 3 2.5 4.5 2.5 7.5a2.5 2.5 0 0 1-5 0C9.5 6.5 11.5 5 12 2z" />
		<path d="M5 14h14" />
		<path d="M6.5 17.5h11" />
		<path d="M9 21h6" />
	</svg>
	<svg
		v-else-if="iconKey === 'server'"
		viewBox="0 0 24 24"
		:width="size"
		:height="size"
		fill="none"
		stroke="currentColor"
		stroke-width="2"
		stroke-linecap="round"
		stroke-linejoin="round"
	>
		<rect x="2" y="3" width="20" height="7" rx="2" />
		<rect x="2" y="14" width="20" height="7" rx="2" />
		<line x1="6" y1="6.5" x2="6.01" y2="6.5" />
		<line x1="6" y1="17.5" x2="6.01" y2="17.5" />
	</svg>
	<svg
		v-else-if="iconKey === 'cloud'"
		viewBox="0 0 24 24"
		:width="size"
		:height="size"
		fill="none"
		stroke="currentColor"
		stroke-width="2"
		stroke-linecap="round"
		stroke-linejoin="round"
	>
		<path d="M17.5 19H9a7 7 0 1 1 6.71-9h1.79a4.5 4.5 0 1 1 0 9Z" />
		<path d="M9 13h6" />
	</svg>
	<svg
		v-else-if="iconKey === 'cloud_alt'"
		viewBox="0 0 24 24"
		:width="size"
		:height="size"
		fill="none"
		stroke="currentColor"
		stroke-width="2"
		stroke-linecap="round"
		stroke-linejoin="round"
	>
		<path d="M18 10h-1.26A8 8 0 1 0 9 20h9a5 5 0 0 0 0-10z" />
		<path d="M10 14l2-2 2 2" />
	</svg>
	<svg
		v-else-if="iconKey === 'shield'"
		viewBox="0 0 24 24"
		:width="size"
		:height="size"
		fill="none"
		stroke="currentColor"
		stroke-width="2"
		stroke-linecap="round"
		stroke-linejoin="round"
	>
		<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z" />
		<path d="m9 12 2 2 4-4" />
	</svg>
	<svg
		v-else-if="iconKey === 'bell'"
		viewBox="0 0 24 24"
		:width="size"
		:height="size"
		fill="none"
		stroke="currentColor"
		stroke-width="2"
		stroke-linecap="round"
		stroke-linejoin="round"
	>
		<path d="M18 8a6 6 0 0 0-12 0c0 7-3 9-3 9h18s-3-2-3-9" />
		<path d="M13.73 21a2 2 0 0 1-3.46 0" />
	</svg>
	<svg
		v-else-if="iconKey === 'activity'"
		viewBox="0 0 24 24"
		:width="size"
		:height="size"
		fill="none"
		stroke="currentColor"
		stroke-width="2"
		stroke-linecap="round"
		stroke-linejoin="round"
	>
		<polyline points="22 12 18 12 15 21 9 3 6 12 2 12" />
	</svg>
	<svg
		v-else-if="iconKey === 'chat'"
		viewBox="0 0 24 24"
		:width="size"
		:height="size"
		fill="none"
		stroke="currentColor"
		stroke-width="2"
		stroke-linecap="round"
		stroke-linejoin="round"
	>
		<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" />
	</svg>
	<svg
		v-else-if="iconKey === 'database'"
		viewBox="0 0 24 24"
		:width="size"
		:height="size"
		fill="none"
		stroke="currentColor"
		stroke-width="2"
		stroke-linecap="round"
		stroke-linejoin="round"
	>
		<ellipse cx="12" cy="5" rx="9" ry="3" />
		<path d="M3 5v14a9 3 0 0 0 18 0V5" />
		<path d="M3 12a9 3 0 0 0 18 0" />
	</svg>
	<svg
		v-else-if="iconKey === 'link'"
		viewBox="0 0 24 24"
		:width="size"
		:height="size"
		fill="none"
		stroke="currentColor"
		stroke-width="2"
		stroke-linecap="round"
		stroke-linejoin="round"
	>
		<path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71" />
		<path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71" />
	</svg>
	<svg
		v-else-if="iconKey === 'sparkles'"
		viewBox="0 0 24 24"
		:width="size"
		:height="size"
		fill="none"
		stroke="currentColor"
		stroke-width="2"
		stroke-linecap="round"
		stroke-linejoin="round"
	>
		<path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9L12 3z" />
		<circle cx="19" cy="18" r="2" />
	</svg>
	<svg
		v-else-if="iconKey === 'users'"
		viewBox="0 0 24 24"
		:width="size"
		:height="size"
		fill="none"
		stroke="currentColor"
		stroke-width="2"
		stroke-linecap="round"
		stroke-linejoin="round"
	>
		<path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2" />
		<circle cx="9" cy="7" r="4" />
		<path d="M23 21v-2a4 4 0 0 0-3-3.87" />
		<path d="M16 3.13a4 4 0 0 1 0 7.75" />
	</svg>
	<svg
		v-else-if="iconKey === 'cpu'"
		viewBox="0 0 24 24"
		:width="size"
		:height="size"
		fill="none"
		stroke="currentColor"
		stroke-width="2"
		stroke-linecap="round"
		stroke-linejoin="round"
	>
		<rect x="4" y="4" width="16" height="16" rx="2" />
		<rect x="9" y="9" width="6" height="6" />
		<line x1="9" y1="1" x2="9" y2="4" />
		<line x1="15" y1="1" x2="15" y2="4" />
		<line x1="9" y1="20" x2="9" y2="23" />
		<line x1="15" y1="20" x2="15" y2="23" />
		<line x1="20" y1="9" x2="23" y2="9" />
		<line x1="20" y1="14" x2="23" y2="14" />
		<line x1="1" y1="9" x2="4" y2="9" />
		<line x1="1" y1="14" x2="4" y2="14" />
	</svg>
	<svg
		v-else
		viewBox="0 0 24 24"
		:width="size"
		:height="size"
		fill="none"
		stroke="currentColor"
		stroke-width="2"
		stroke-linecap="round"
		stroke-linejoin="round"
	>
		<path d="M18 16.98h-5.99c-1.1 0-1.95.94-2.48 1.9A4 4 0 0 1 2 17c.01-.7.2-1.4.57-2" />
		<path d="m6 17 3.13-5.78c.53-.97.1-2.18-.5-3.1a4 4 0 1 1 6.89-4.06" />
		<path d="m12 6 3.13 5.73C15.66 12.7 16.9 13 18 13a4 4 0 0 1 0 8" />
	</svg>
</template>
