<script setup lang="ts">
import { ref } from 'vue';
import { useI18n } from 'vue-i18n';
import type { AlertItem } from '/@/api/bubusentry/alert';
import type { AlertHandleActionCode } from '/@/api/bubusentry/workspace';
import { SEVERITY_META } from '/@/constants/bubusentry';
import { alertStatusLabel } from '/@/utils/bubuDomainI18n';
import { HANDLING_TAG_TYPES, type AlertGroupBucket } from './useAlertFormatters';

defineProps<{
	loading: boolean;
	loadingMore: boolean;
	hasMoreAlerts: boolean;
	alerts: AlertItem[];
	total: number;
	selectedAlert: AlertItem | null;
	canHandle: boolean;
	facetsCollapsed: boolean;
	groupByKey: string;
	availableGroupKeys: string[];
	groupedAlerts: AlertGroupBucket[];
	collapsedGroups: Record<string, boolean>;
	checkedAlertIds: number[];
	allVisibleChecked: boolean;
	someVisibleChecked: boolean;
	hasCheckedOpenAlerts: boolean;
	hasCheckedClosedAlerts: boolean;
	getHandlingStatusLabel: (status?: string | null) => string;
}>();

const emit = defineEmits<{
	(e: 'toggle-facets'): void;
	(e: 'update:groupByKey', val: string): void;
	(e: 'toggle-check-all', val: boolean | string | number): void;
	(e: 'toggle-check-alert', alertId: number, val: boolean | string | number): void;
	(e: 'clear-checked'): void;
	(e: 'open-handle', action: AlertHandleActionCode, targetIds?: number[]): void;
	(e: 'merge-selected'): void;
	(e: 'merge-group', items: AlertItem[], hint: string): void;
	(e: 'attach-alerts', ids: number[], label: string): void;
	(e: 'toggle-group', key: string): void;
	(e: 'select-alert', row: AlertItem): void;
	(e: 'filter-host', host: string): void;
	(e: 'scroll', ev: Event): void;
	(e: 'load-more'): void;
}>();

const { t } = useI18n();
const alertStreamRef = ref<HTMLElement | null>(null);
const severityMeta: Record<string, { color: string; bg: string }> = SEVERITY_META;
const handlingTagTypes = HANDLING_TAG_TYPES;

function scrollAlertIntoView(alertId: number, behavior: ScrollBehavior = 'smooth') {
	const el = alertStreamRef.value?.querySelector<HTMLElement>(`[data-alert-id="${alertId}"]`);
	el?.scrollIntoView({ block: 'center', behavior });
}

defineExpose({ scrollAlertIntoView });
</script>

<template>
	<section class="pane-stream" v-loading="loading">
		<div class="pane-title stream-head-bar">
			<div class="stream-head-left">
				<el-button size="small" plain class="facets-toggle-btn" @click="emit('toggle-facets')">
					{{ facetsCollapsed ? t('message.bubu.alerts.facets.toggleShow') : t('message.bubu.alerts.facets.toggleHide') }}
				</el-button>
				<el-checkbox
					v-if="canHandle && alerts.length > 0"
					:model-value="allVisibleChecked"
					:indeterminate="someVisibleChecked"
					@change="(val: any) => emit('toggle-check-all', val)"
				/>
				<span v-if="groupByKey">
					{{ t('message.bubu.alerts.stream.groupedTitle', { groups: groupedAlerts.length, count: alerts.length }) }}
				</span>
				<span v-else>{{ t('message.bubu.alerts.stream.liveTitle', { loaded: alerts.length, total }) }}</span>
			</div>
			<el-select
				:model-value="groupByKey"
				size="small"
				clearable
				filterable
				allow-create
				default-first-option
				:placeholder="t('message.bubu.alerts.group.placeholder')"
				style="width: 158px"
				@update:model-value="(v) => emit('update:groupByKey', v || '')"
			>
				<el-option-group :label="t('message.bubu.alerts.group.commonDimensions')">
					<el-option :label="t('message.bubu.alerts.group.byHost')" value="__host__" />
					<el-option :label="t('message.bubu.alerts.group.bySource')" value="__integration__" />
					<el-option :label="t('message.bubu.alerts.group.byIncident')" value="__incident__" />
				</el-option-group>
				<el-option-group v-if="availableGroupKeys.length > 0" :label="t('message.bubu.alerts.group.byTagGroup')">
					<el-option
						v-for="k in availableGroupKeys"
						:key="k"
						:label="t('message.bubu.alerts.group.byTagItem', { key: k })"
						:value="k"
					/>
				</el-option-group>
			</el-select>
		</div>

		<!-- Multi-Select Batch Handling & Manual Aggregation Action Bar -->
		<div v-if="canHandle && checkedAlertIds.length > 0" class="batch-merge-bar">
			<div class="batch-bar-row">
				<span class="batch-cnt">{{ t('message.bubu.alerts.actions.selectedCount', { count: checkedAlertIds.length }) }}</span>
				<el-button size="small" type="warning" @click="emit('open-handle', 'process', checkedAlertIds)">
					{{ t('message.bubu.alerts.actions.process') }}
				</el-button>
				<el-button size="small" @click="emit('open-handle', 'observe', checkedAlertIds)">
					{{ t('message.bubu.alerts.actions.observe') }}
				</el-button>
				<el-button size="small" type="info" plain @click="emit('open-handle', 'ignore', checkedAlertIds)">
					{{ t('message.bubu.alerts.actions.ignore') }}
				</el-button>
				<el-button v-if="hasCheckedOpenAlerts" size="small" type="danger" @click="emit('open-handle', 'close', checkedAlertIds)">
					{{ t('message.bubu.alerts.actions.close') }}
				</el-button>
				<el-button
					v-if="hasCheckedClosedAlerts"
					size="small"
					type="primary"
					plain
					@click="emit('open-handle', 'reopen', checkedAlertIds)"
				>
					{{ t('message.bubu.alerts.actions.reopen') }}
				</el-button>
			</div>
			<div class="batch-bar-row">
				<el-button size="small" type="primary" @click="emit('merge-selected')">
					{{ t('message.bubu.alerts.actions.mergeNewIncident') }}
				</el-button>
				<el-button
					size="small"
					plain
					@click="
						emit(
							'attach-alerts',
							checkedAlertIds,
							t('message.bubu.alerts.attachDialog.selectedCountLabel', { count: checkedAlertIds.length })
						)
					"
				>
					{{ t('message.bubu.alerts.actions.batchAttachIncident') }}
				</el-button>
				<el-button size="small" link type="info" class="batch-clear-btn" @click="emit('clear-checked')">
					{{ t('message.bubu.alerts.actions.clearSelection') }}
				</el-button>
			</div>
		</div>

		<div ref="alertStreamRef" class="stream-list" @scroll="(ev) => emit('scroll', ev)">
			<!-- Grouped by Tag / Host / Source View -->
			<template v-if="groupByKey">
				<div v-for="grp in groupedAlerts" :key="grp.key" class="tag-group-card">
					<div class="tag-group-head" @click="emit('toggle-group', grp.key)">
						<div class="tg-left">
							<span class="tg-chevron">{{ collapsedGroups[grp.key] ? '▸' : '▾' }}</span>
							<span
								class="sev-badge"
								:style="{
									color: severityMeta[grp.highestSeverity]?.color,
									backgroundColor: severityMeta[grp.highestSeverity]?.bg,
								}"
							>
								{{ grp.highestSeverity }}
							</span>
							<span class="tg-label" :title="grp.label">{{ grp.label }}</span>
							<el-tag size="small" type="info" effect="plain" class="mono">
								{{ t('message.bubu.alerts.group.itemCount', { count: grp.items.length }) }}
							</el-tag>
						</div>
						<div v-if="canHandle" class="tg-ops" @click.stop>
							<el-button
								link
								type="primary"
								size="small"
								@click="emit('merge-group', grp.items, grp.rawValue || grp.label)"
							>
								{{ t('message.bubu.alerts.group.mergeGroupBtn') }}
							</el-button>
							<el-button
								link
								type="info"
								size="small"
								@click="
									emit(
										'attach-alerts',
										grp.items.map((x) => x.id),
										t('message.bubu.alerts.group.attachContextLabel', {
											label: grp.label,
											count: grp.items.length,
										})
									)
								"
							>
								{{ t('message.bubu.alerts.group.attachGroupBtn') }}
							</el-button>
						</div>
					</div>
					<div v-if="!collapsedGroups[grp.key]" class="tag-group-body">
						<div
							v-for="row in grp.items"
							:key="row.id"
							:data-alert-id="row.id"
							class="alert-row"
							:class="{
								selected: selectedAlert?.id === row.id,
								resolved: row.status === 'resolved',
								silenced: row.is_silenced,
							}"
							@click="emit('select-alert', row)"
						>
							<span class="sev-bar" :style="{ backgroundColor: severityMeta[row.severity]?.color || '#64748B' }" />
							<div v-if="canHandle" class="row-check" @click.stop>
								<el-checkbox
									:model-value="checkedAlertIds.includes(row.id)"
									@change="(v: any) => emit('toggle-check-alert', row.id, v)"
								/>
							</div>
							<div class="row-body">
								<div class="row-top">
									<span
										class="sev-badge"
										:style="{
											color: severityMeta[row.severity]?.color,
											backgroundColor: severityMeta[row.severity]?.bg,
										}"
									>
										{{ row.severity }}
									</span>
									<span class="row-title" :title="row.title">
										<del v-if="row.status === 'resolved'">{{ row.title }}</del>
										<span v-else>{{ row.title }}</span>
									</span>
								</div>
								<div class="row-meta">
									<el-tag v-if="row.incident_no" size="small" type="primary" effect="plain" class="mono">
										{{ row.incident_no }}
									</el-tag>
									<el-tag v-if="row.has_ai_adopted" size="small" type="success" effect="light">
										{{ t('message.bubu.alerts.badges.aiAdopted') }}
									</el-tag>
									<el-tag v-else-if="row.has_ai_diagnosis" size="small" effect="plain" class="ai-badge-pill">
										{{ t('message.bubu.alerts.badges.aiDiagnosed') }}
									</el-tag>
									<el-tag v-if="row.is_silenced" size="small" type="info" effect="plain">
										{{ alertStatusLabel('silenced') }}
									</el-tag>
									<el-tag v-if="row.is_inhibited" size="small" type="warning" effect="plain">
										{{ alertStatusLabel('suppressed') }}
									</el-tag>
									<el-tag v-if="row.is_flapping" size="small" type="danger" effect="plain">
										{{ alertStatusLabel('flapping') }}
									</el-tag>
									<el-tag v-if="row.status === 'resolved'" size="small" type="success" effect="plain">
										{{ alertStatusLabel('resolved') }}
									</el-tag>
									<button v-if="row.host" type="button" class="host-link mono" @click.stop="emit('filter-host', row.host)">
										{{ row.host }}
									</button>
									<span class="time-text">{{ row.last_fired_at }}</span>
								</div>
							</div>
							<div class="row-status-col">
								<el-badge :value="row.trigger_count" :max="99" :hidden="row.trigger_count <= 1" class="status-badge">
									<el-tag size="small" effect="light" :type="handlingTagTypes[row.handling_status] || 'info'">
										{{ getHandlingStatusLabel(row.handling_status) }}
									</el-tag>
								</el-badge>
								<span v-if="row.handled_by_name" class="handler-name" :title="row.handled_by_name">
									{{ row.handled_by_name }}
								</span>
							</div>
						</div>
					</div>
				</div>
			</template>

			<!-- Flat Real-Time Stream -->
			<template v-else>
				<div
					v-for="row in alerts"
					:key="row.id"
					:data-alert-id="row.id"
					class="alert-row"
					:class="{
						selected: selectedAlert?.id === row.id,
						resolved: row.status === 'resolved',
						silenced: row.is_silenced,
					}"
					@click="emit('select-alert', row)"
				>
					<span class="sev-bar" :style="{ backgroundColor: severityMeta[row.severity]?.color || '#64748B' }" />
					<div v-if="canHandle" class="row-check" @click.stop>
						<el-checkbox
							:model-value="checkedAlertIds.includes(row.id)"
							@change="(v: any) => emit('toggle-check-alert', row.id, v)"
						/>
					</div>
					<div class="row-body">
						<div class="row-top">
							<span
								class="sev-badge"
								:style="{
									color: severityMeta[row.severity]?.color,
									backgroundColor: severityMeta[row.severity]?.bg,
								}"
							>
								{{ row.severity }}
							</span>
							<span class="row-title" :title="row.title">
								<del v-if="row.status === 'resolved'">{{ row.title }}</del>
								<span v-else>{{ row.title }}</span>
							</span>
						</div>
						<div class="row-meta">
							<el-tag v-if="row.incident_no" size="small" type="primary" effect="plain" class="mono">
								{{ row.incident_no }}
							</el-tag>
							<el-tag v-if="row.has_ai_adopted" size="small" type="success" effect="light">
								{{ t('message.bubu.alerts.badges.aiAdopted') }}
							</el-tag>
							<el-tag v-else-if="row.has_ai_diagnosis" size="small" effect="plain" class="ai-badge-pill">
								{{ t('message.bubu.alerts.badges.aiDiagnosed') }}
							</el-tag>
							<el-tag v-if="row.is_silenced" size="small" type="info" effect="plain">
								{{ alertStatusLabel('silenced') }}
							</el-tag>
							<el-tag v-if="row.is_inhibited" size="small" type="warning" effect="plain">
								{{ alertStatusLabel('suppressed') }}
							</el-tag>
							<el-tag v-if="row.is_flapping" size="small" type="danger" effect="plain">
								{{ alertStatusLabel('flapping') }}
							</el-tag>
							<el-tag v-if="row.status === 'resolved'" size="small" type="success" effect="plain">
								{{ alertStatusLabel('resolved') }}
							</el-tag>
							<button v-if="row.host" type="button" class="host-link mono" @click.stop="emit('filter-host', row.host)">
								{{ row.host }}
							</button>
							<span class="time-text">{{ row.last_fired_at }}</span>
						</div>
					</div>
					<div class="row-status-col">
						<el-badge :value="row.trigger_count" :max="99" :hidden="row.trigger_count <= 1" class="status-badge">
							<el-tag size="small" effect="light" :type="handlingTagTypes[row.handling_status] || 'info'">
								{{ getHandlingStatusLabel(row.handling_status) }}
							</el-tag>
						</el-badge>
						<span v-if="row.handled_by_name" class="handler-name" :title="row.handled_by_name">
							{{ row.handled_by_name }}
						</span>
					</div>
				</div>
			</template>

			<div v-if="!loading && alerts.length === 0" class="empty-hint">{{ t('message.bubu.alerts.stream.empty') }}</div>
			<div v-if="alerts.length > 0" class="waterfall-footer">
				<span v-if="loadingMore" class="waterfall-muted">{{ t('message.bubu.alerts.stream.loadingMore') }}</span>
				<el-button v-else-if="hasMoreAlerts" link type="primary" size="small" @click="emit('load-more')">
					{{ t('message.bubu.alerts.stream.loadMore', { loaded: alerts.length, total }) }}
				</el-button>
				<span v-else class="waterfall-muted">{{ t('message.bubu.alerts.stream.allLoaded', { count: alerts.length }) }}</span>
			</div>
		</div>
	</section>
</template>

<style scoped lang="scss">
.pane-stream {
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #e2e6ec);
	border-radius: var(--ah-radius-card, 12px);
	display: flex;
	flex-direction: column;
	min-height: 0;
	overflow: hidden;
}
.facets-toggle-btn {
	border-radius: var(--ah-radius-sm, 6px);
}
.pane-title {
	padding: 10px 12px;
	font-size: 12px;
	font-weight: 600;
	color: var(--ah-ink-secondary, #4b5563);
	border-bottom: 1px solid var(--ah-border, #eef0f4);
	background: var(--ah-surface-subtle, #fafbfc);
}
.stream-head-bar {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 8px;
}
.stream-head-left {
	display: flex;
	align-items: center;
	gap: 6px;
	min-width: 0;
}
.batch-merge-bar {
	display: flex;
	flex-direction: column;
	gap: 6px;
	padding: 8px 10px;
	background: var(--ah-tint-info-bg, #eff6ff);
	border-bottom: 1px solid var(--ah-tint-info-border, #bfdbfe);
	font-size: 12px;
	color: var(--ah-tint-info-fg, #1e40af);
}
.batch-bar-row {
	display: flex;
	align-items: center;
	gap: 6px;
	flex-wrap: wrap;
}
.batch-cnt {
	margin-right: 4px;
}
.batch-clear-btn {
	margin-left: auto;
}
.stream-list {
	flex: 1;
	overflow-y: auto;
	padding: 8px;
}
.alert-row {
	display: flex;
	border: 1px solid var(--ah-border, #eef0f4);
	border-radius: 5px;
	margin-bottom: 6px;
	cursor: pointer;
	overflow: hidden;
	background: var(--ah-surface, #ffffff);
	&:hover {
		border-color: var(--ah-border-strong, #cbd5e1);
	}
	&.selected {
		border-color: #2563eb;
		background: var(--ah-tint-info-bg, #f8fbff);
	}
	&.resolved {
		opacity: 0.72;
	}
}
.sev-bar {
	width: 4px;
	flex-shrink: 0;
}
.row-check {
	display: flex;
	align-items: center;
	padding-left: 6px;
}
.row-body {
	flex: 1;
	padding: 8px 10px;
	min-width: 0;
}
.row-status-col {
	width: 92px;
	flex-shrink: 0;
	display: flex;
	flex-direction: column;
	align-items: center;
	justify-content: center;
	gap: 4px;
	padding: 8px 10px 8px 8px;
	border-left: 1px solid var(--ah-border-subtle, #f1f5f9);
	background: var(--ah-surface-subtle, #fafbfc);
}
.status-badge :deep(.el-badge__content) {
	font-size: 10px;
	height: 15px;
	line-height: 15px;
	padding: 0 4px;
}
.handler-name {
	font-size: 11px;
	color: var(--ah-ink-muted, #6b7280);
	max-width: 76px;
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.row-top {
	display: flex;
	align-items: center;
	gap: 6px;
	margin-bottom: 6px;
}
.sev-badge {
	font-size: 11px;
	font-weight: 700;
	padding: 1px 6px;
	border-radius: 4px;
	flex-shrink: 0;
}
.row-title {
	font-size: 13px;
	font-weight: 600;
	color: var(--ah-ink-strong, #111827);
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.row-meta {
	display: flex;
	align-items: center;
	gap: 6px;
	flex-wrap: wrap;
	font-size: 11px;
	color: var(--ah-ink-muted, #6b7280);
}
.host-link {
	border: 1px solid var(--ah-tint-info-border, #dbeafe);
	background: var(--ah-tint-info-bg, #eff6ff);
	color: var(--ah-tint-info-fg, #1d4ed8);
	border-radius: 3px;
	padding: 0 5px;
	font-size: 11px;
	cursor: pointer;
}
.time-text {
	margin-left: auto;
}
.ai-badge-pill {
	color: var(--ah-tint-purple-fg, #6d28d9) !important;
	border-color: var(--ah-tint-purple-border, #ddd6fe) !important;
	background: var(--ah-tint-purple-bg, #f5f3ff) !important;
}
.tag-group-card {
	border-bottom: 1px solid var(--ah-border, #e2e8f0);
	background: var(--ah-surface, #ffffff);
}
.tag-group-head {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 8px;
	padding: 8px 10px;
	background: var(--ah-surface-subtle, #f8fafc);
	border-bottom: 1px solid var(--ah-border, #e2e8f0);
	cursor: pointer;
	user-select: none;
	&:hover {
		background: var(--ah-surface-subtle, #f1f5f9);
	}
}
.tg-left {
	display: flex;
	align-items: center;
	gap: 6px;
	min-width: 0;
	flex: 1;
}
.tg-chevron {
	font-size: 12px;
	color: var(--ah-ink-muted, #64748b);
	width: 12px;
	text-align: center;
	flex-shrink: 0;
}
.tg-label {
	font-size: 12.5px;
	font-weight: 700;
	color: var(--ah-ink-strong, #0f172a);
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.tg-ops {
	display: flex;
	align-items: center;
	gap: 4px;
	flex-shrink: 0;
}
.tag-group-body {
	padding-left: 6px;
	background: var(--ah-surface, #ffffff);
}
.empty-hint {
	text-align: center;
	color: #9ca3af;
	font-size: 13px;
	padding: 24px 12px;
}
.waterfall-footer {
	text-align: center;
	padding: 10px 0 6px;
}
.waterfall-muted {
	font-size: 12px;
	color: #94a3b8;
}
.mono {
	font-family: 'JetBrains Mono', 'SFMono-Regular', Menlo, monospace;
}
</style>
