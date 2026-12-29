<script setup lang="ts">
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { routingApi, type RoutingReplayResult, type RoutingRuleItem } from '/@/api/bubusentry/incident';

const { t } = useI18n();

const replayDrawerVisible = ref(false);
const replayLoading = ref(false);
const replayWindowHours = ref(72);
const replayDraftRule = ref<Partial<RoutingRuleItem> | null>(null);
const replayResult = ref<RoutingReplayResult | null>(null);

const replayActionLabel = computed<Record<string, string>>(() => ({
	create_new: t('message.bubu.routing.replayActionCreateNew'),
	create_new_linked: t('message.bubu.routing.replayActionCreateNewLinked'),
	merge_by_group_key: t('message.bubu.routing.replayActionMergeByGroupKey'),
	merge_by_topology: t('message.bubu.routing.replayActionMergeByTopology'),
	unrouted: t('message.bubu.routing.replayActionUnrouted'),
}));

const sampleTagLabel = computed<Record<string, string>>(() => ({
	silence_expired: t('message.bubu.routing.sampleTagSilenceExpired'),
	inhibit_recovered: t('message.bubu.routing.sampleTagInhibitRecovered'),
	flapping: t('message.bubu.routing.sampleTagFlapping'),
	historically_unrouted: t('message.bubu.routing.sampleTagHistoricallyUnrouted'),
}));

function formatDelta(val: number): string {
	if (val > 0) return `+${val}`;
	return String(val);
}

async function runHistoricalReplay() {
	replayLoading.value = true;
	try {
		replayResult.value = await routingApi.replay({
			window_hours: replayWindowHours.value,
			limit: 200,
			draft_rule: replayDraftRule.value,
		});
	} finally {
		replayLoading.value = false;
	}
}

async function open(draftRule: Partial<RoutingRuleItem> | null = null) {
	replayDraftRule.value = draftRule;
	replayDrawerVisible.value = true;
	await runHistoricalReplay();
}

defineExpose({ open });
</script>

<template>
	<el-drawer
		v-model="replayDrawerVisible"
		:title="replayDraftRule ? t('message.bubu.routing.replayDraftTitle') : t('message.bubu.routing.replayCurrentTitle')"
		size="72%"
		destroy-on-close
	>
		<div class="replay-body" v-loading="replayLoading">
			<div class="replay-toolbar">
				<div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap">
					<span class="muted">{{ t('message.bubu.routing.replayWindowLabel') }}</span>
					<el-select v-model="replayWindowHours" size="small" style="width: 140px" @change="runHistoricalReplay">
						<el-option :label="t('message.bubu.routing.replayWindow24h')" :value="24" />
						<el-option :label="t('message.bubu.routing.replayWindow72h')" :value="72" />
						<el-option :label="t('message.bubu.routing.replayWindow7d')" :value="168" />
						<el-option :label="t('message.bubu.routing.replayWindow30d')" :value="720" />
					</el-select>
					<el-tag size="small" type="success" effect="light">
						{{ t('message.bubu.routing.replayReadOnlyBadge') }}
					</el-tag>
				</div>
				<el-button size="small" type="primary" plain @click="runHistoricalReplay">
					{{ t('message.bubu.routing.replayRerunBtn') }}
				</el-button>
			</div>

			<template v-if="replayResult">
				<div class="replay-coverage">
					<el-tag size="small" type="info" effect="plain">
						{{ t('message.bubu.routing.coverageTotal', { count: replayResult.sample_count }) }}
					</el-tag>
					<el-tag size="small" type="warning" effect="plain">
						{{ t('message.bubu.routing.coverageSilenceExpired', { count: replayResult.coverage.silence_expired }) }}
					</el-tag>
					<el-tag size="small" type="warning" effect="plain">
						{{ t('message.bubu.routing.coverageInhibitRecovered', { count: replayResult.coverage.inhibit_recovered }) }}
					</el-tag>
					<el-tag size="small" type="primary" effect="plain">
						{{ t('message.bubu.routing.coverageFlapping', { count: replayResult.coverage.flapping }) }}
					</el-tag>
					<el-tag size="small" type="info" effect="plain">
						{{ t('message.bubu.routing.coverageUnroutedBaseline', { count: replayResult.coverage.unrouted_baseline }) }}
					</el-tag>
				</div>

				<div class="replay-kpi-grid">
					<div class="replay-kpi-card">
						<div class="kpi-label">{{ t('message.bubu.routing.kpiIncidents') }}</div>
						<div class="kpi-val">
							{{ replayResult.baseline.incident_count }} → {{ replayResult.proposed.incident_count }}
							<span class="kpi-delta">({{ formatDelta(replayResult.diff_summary.incident_delta) }})</span>
						</div>
					</div>
					<div class="replay-kpi-card">
						<div class="kpi-label">{{ t('message.bubu.routing.kpiCrossTeamMerge') }}</div>
						<div class="kpi-val">
							{{ replayResult.baseline.cross_team_merge_count }} → {{ replayResult.proposed.cross_team_merge_count }}
							<span class="kpi-delta">({{ formatDelta(replayResult.diff_summary.cross_team_merge_delta) }})</span>
						</div>
					</div>
					<div class="replay-kpi-card">
						<div class="kpi-label">{{ t('message.bubu.routing.kpiUnrouted') }}</div>
						<div class="kpi-val">
							{{ replayResult.baseline.unrouted_count }} → {{ replayResult.proposed.unrouted_count }}
							<span class="kpi-delta">({{ formatDelta(replayResult.diff_summary.unrouted_delta) }})</span>
						</div>
					</div>
					<div class="replay-kpi-card">
						<div class="kpi-label">{{ t('message.bubu.routing.kpiNotifications') }}</div>
						<div class="kpi-val">
							{{ replayResult.baseline.estimated_notifications }} → {{ replayResult.proposed.estimated_notifications }}
							<span class="kpi-delta">({{ formatDelta(replayResult.diff_summary.notification_delta) }})</span>
						</div>
					</div>
				</div>

				<div class="replay-diff-title">
					{{ t('message.bubu.routing.diffTableTitle', { count: replayResult.diff_summary.changed_samples_count }) }}
				</div>
				<el-table
					v-if="replayResult.changed_samples.length > 0"
					:data="replayResult.changed_samples"
					size="small"
					border
					max-height="420"
				>
					<el-table-column :label="t('message.bubu.routing.colReplayAlert')" min-width="200">
						<template #default="{ row }">
							<div><b>#{{ row.alert_id }}</b> [{{ row.severity }}] {{ row.title }}</div>
							<div class="tag-wrap" style="margin-top: 3px">
								<el-tag v-for="tag in row.sample_tags" :key="tag" size="small" type="warning" effect="plain">
									{{ sampleTagLabel[tag] || tag }}
								</el-tag>
							</div>
						</template>
					</el-table-column>
					<el-table-column :label="t('message.bubu.routing.colReplayBaseline')" min-width="190">
						<template #default="{ row }">
							<div>
								<el-tag size="small" type="info" effect="plain">
									{{ replayActionLabel[row.baseline.action] || row.baseline.action }}
								</el-tag>
								<span v-if="row.baseline.rule_name" style="margin-left: 6px">{{ row.baseline.rule_name }}</span>
							</div>
							<div class="rule-sub">
								{{
									t('message.bubu.routing.replayOwnerAndNotify', {
										owner: row.baseline.owner || t('message.bubu.routing.replayUnclaimed'),
										count: row.baseline.notify_count,
									})
								}}
							</div>
						</template>
					</el-table-column>
					<el-table-column :label="t('message.bubu.routing.colReplayProposed')" min-width="220">
						<template #default="{ row }">
							<div>
								<el-tag
									size="small"
									:type="row.proposed.action === 'unrouted' ? 'warning' : 'success'"
									effect="light"
								>
									{{ replayActionLabel[row.proposed.action] || row.proposed.action }}
								</el-tag>
								<span v-if="row.proposed.rule_name" style="margin-left: 6px">{{ row.proposed.rule_name }}</span>
							</div>
							<div class="rule-sub">
								{{
									t('message.bubu.routing.replayOwnerAndNotify', {
										owner: row.proposed.owner || t('message.bubu.routing.replayUnclaimed'),
										count: row.proposed.notify_count,
									})
								}}
							</div>
							<div class="rule-sub">{{ row.proposed.reason }}</div>
						</template>
					</el-table-column>
				</el-table>
				<el-empty v-else :description="t('message.bubu.routing.replayNoDiff')" :image-size="60" />
			</template>
		</div>
	</el-drawer>
</template>

<style scoped>
.muted {
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
}
.rule-sub {
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
	margin-top: 2px;
}
.tag-wrap {
	display: flex;
	flex-wrap: wrap;
	gap: 4px;
}
.replay-body {
	display: flex;
	flex-direction: column;
	gap: 12px;
}
.replay-toolbar {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 10px;
}
.replay-coverage {
	display: flex;
	flex-wrap: wrap;
	gap: 6px;
}
.replay-kpi-grid {
	display: grid;
	grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
	gap: 10px;
}
.replay-kpi-card {
	border: 1px solid var(--ah-border, #e5e7eb);
	border-radius: 8px;
	padding: 10px 12px;
	background: var(--ah-surface-subtle, #fafcff);
}
.kpi-label {
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
	margin-bottom: 4px;
}
.kpi-val {
	font-size: 16px;
	font-weight: 700;
	color: var(--ah-ink-strong, #0f172a);
}
.kpi-delta {
	font-size: 12px;
	font-weight: 600;
	color: #2563eb;
	margin-left: 4px;
}
.replay-diff-title {
	font-size: 13px;
	font-weight: 600;
	color: var(--ah-ink-strong, #111827);
}
</style>
