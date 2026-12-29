<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import { useRouter } from 'vue-router';
import type { CorrelatedChangeItem } from '/@/api/bubusentry/insights';
import { formatDateTime } from '/@/utils/bubusentryFormat';

defineProps<{
	changes: CorrelatedChangeItem[];
	windowBefore: number;
	windowAfter: number;
	canHandle: boolean;
}>();

const emit = defineEmits<{
	(e: 'change-window', minutes: number): void;
	(e: 'record-clue', change: CorrelatedChangeItem): void;
}>();

const { t } = useI18n();
const router = useRouter();
const formatTime = (val?: string | null) => formatDateTime(val);
</script>

<template>
	<div class="incident-changes-tab">
		<div class="insight-toolbar">
			<div class="insight-toolbar-left">
				<span>{{ t('message.bubu.incidents.changes.windowBeforeLabel') }}</span>
				<el-select
					:model-value="windowBefore"
					size="small"
					style="width: 108px"
					@change="(val: number) => emit('change-window', val)"
				>
					<el-option :value="15" :label="t('message.bubu.incidents.changes.window15m')" />
					<el-option :value="30" :label="t('message.bubu.incidents.changes.window30m')" />
					<el-option :value="60" :label="t('message.bubu.incidents.changes.window1h')" />
					<el-option :value="120" :label="t('message.bubu.incidents.changes.window2h')" />
					<el-option :value="360" :label="t('message.bubu.incidents.changes.window6h')" />
					<el-option :value="1440" :label="t('message.bubu.incidents.changes.window24h')" />
				</el-select>
				<span>{{ t('message.bubu.incidents.changes.windowAfterLabel', { minutes: windowAfter }) }}</span>
			</div>
			<div>
				<el-button link type="primary" size="small" @click="router.push('/bubusentry/changes')">
					{{ t('message.bubu.incidents.changes.manageAll') }}
				</el-button>
			</div>
		</div>

		<el-empty
			v-if="changes.length === 0"
			:description="t('message.bubu.incidents.changes.empty')"
			:image-size="64"
		/>
		<div v-else class="change-card-list">
			<div v-for="chg in changes" :key="chg.id" class="chg-card" :class="`match-${chg.match_level}`">
				<div class="chg-card-top">
					<div class="chg-badges">
						<span class="delta-pill" :class="{ before: chg.delta_minutes <= 0 }">
							{{ chg.delta_label }}
						</span>
						<el-tag
							size="small"
							:type="chg.match_level === 'high' ? 'danger' : chg.match_level === 'medium' ? 'warning' : 'info'"
							effect="dark"
						>
							{{
								chg.match_level === 'high'
									? t('message.bubu.incidents.changes.matchHigh')
									: chg.match_level === 'medium'
										? t('message.bubu.incidents.changes.matchMedium')
										: t('message.bubu.incidents.changes.matchLow')
							}}
						</el-tag>
						<el-tag size="small" effect="plain">{{ chg.change_type_label }}</el-tag>
						<span v-if="chg.service" class="mono svc-chip">{{ chg.service }}</span>
						<span v-if="chg.version" class="mono ver-chip">{{ chg.version }}</span>
					</div>
					<div class="chg-ops">
						<a v-if="chg.external_url" :href="chg.external_url" target="_blank" rel="noreferrer" class="ext-link">
							{{ t('message.bubu.incidents.changes.viewPipeline') }}
						</a>
						<el-button v-if="canHandle" link type="primary" size="small" @click="emit('record-clue', chg)">
							{{ t('message.bubu.incidents.changes.recordAsClue') }}
						</el-button>
					</div>
				</div>
				<div class="chg-card-title">{{ chg.title }}</div>
				<div v-if="chg.summary" class="chg-card-summary">{{ chg.summary }}</div>
				<div class="chg-card-meta">
					<span>{{ t('message.bubu.incidents.changes.operatorLabel') }}<b>{{ chg.operator || '—' }}</b></span>
					<span>{{ t('message.bubu.incidents.changes.sourceLabel') }}{{ chg.source || t('message.bubu.incidents.changes.manualSource') }}</span>
					<span class="mono">{{ formatTime(chg.occurred_at) }}</span>
					<span v-if="chg.matched_keys.length > 0" class="matched-keys">
						{{ t('message.bubu.incidents.changes.matchedKeysLabel', { keys: chg.matched_keys.join(', ') }) }}
					</span>
				</div>
			</div>
		</div>
	</div>
</template>

<style scoped>
.insight-toolbar {
	display: flex;
	justify-content: space-between;
	align-items: center;
	margin-bottom: 12px;
	font-size: 12.5px;
	color: var(--ah-ink-secondary, #475569);
	flex-wrap: wrap;
	gap: 8px;
}
.insight-toolbar-left {
	display: flex;
	align-items: center;
	gap: 8px;
}
.change-card-list {
	display: flex;
	flex-direction: column;
	gap: 10px;
}
.chg-card {
	border: 1px solid var(--ah-border, #e2e8f0);
	border-left: 4px solid #94a3b8;
	border-radius: 8px;
	padding: 12px 14px;
	background: var(--ah-surface, #ffffff);
}
.chg-card.match-high {
	border-left-color: #dc2626;
	background: var(--ah-tint-danger-soft, #fffbfa);
}
.chg-card.match-medium {
	border-left-color: #d97706;
}
.chg-card-top {
	display: flex;
	justify-content: space-between;
	align-items: center;
	gap: 8px;
	flex-wrap: wrap;
}
.chg-badges {
	display: flex;
	align-items: center;
	gap: 6px;
	flex-wrap: wrap;
}
.delta-pill {
	font-size: 11.5px;
	font-weight: 700;
	padding: 2px 7px;
	border-radius: 999px;
	background: var(--ah-surface-subtle, #f1f5f9);
	color: var(--ah-ink-secondary, #475569);
}
.delta-pill.before {
	background: var(--ah-tint-danger-pill, #fee2e2);
	color: var(--ah-tint-danger-fg, #b91c1c);
}
.svc-chip {
	background: var(--ah-tint-info-bg, #eff6ff);
	color: var(--ah-tint-info-fg, #1d4ed8);
	padding: 1px 6px;
	border-radius: 4px;
	font-size: 12px;
}
.ver-chip {
	background: var(--ah-surface-subtle, #f8fafc);
	border: 1px solid var(--ah-border, #e2e8f0);
	color: var(--ah-ink, #334155);
	padding: 1px 6px;
	border-radius: 4px;
	font-size: 12px;
}
.chg-ops {
	display: flex;
	align-items: center;
	gap: 10px;
}
.ext-link {
	font-size: 12px;
	color: #2563eb;
	text-decoration: none;
}
.ext-link:hover {
	text-decoration: underline;
}
.chg-card-title {
	margin-top: 6px;
	font-size: 14px;
	font-weight: 600;
	color: var(--ah-ink-strong, #0f172a);
}
.chg-card-summary {
	margin-top: 4px;
	font-size: 12.5px;
	color: var(--ah-ink-secondary, #475569);
}
.chg-card-meta {
	margin-top: 6px;
	display: flex;
	gap: 12px;
	flex-wrap: wrap;
	font-size: 12px;
	color: var(--ah-ink-muted, #64748b);
}
.matched-keys {
	color: var(--ah-tint-warn-fg, #b45309);
	font-weight: 600;
}
.mono {
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}
</style>
