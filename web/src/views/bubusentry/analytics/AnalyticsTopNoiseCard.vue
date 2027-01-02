<script setup lang="ts">
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRouter } from 'vue-router';
import { ArrowDown } from '@element-plus/icons-vue';
import type { AnalyticsTopNoise } from '/@/api/bubusentry/analytics';
import { useWorkspaceStore } from '/@/stores/workspace';
import {
	buildMatchersFromNoiseRow,
	buildSuggestedRuleName,
	getRuleDraftRouteLocation,
	saveRuleDraftPrefill,
	type RuleDraftTarget,
} from '/@/utils/ruleDraftPrefill';

defineProps<{
	topNoise: AnalyticsTopNoise | null;
}>();

const { t } = useI18n();
const router = useRouter();
const workspaceStore = useWorkspaceStore();

const canHandle = computed(() => workspaceStore.activeCapabilities.can_handle);
const canConfigure = computed(() => workspaceStore.activeCapabilities.can_configure);
const noiseTab = ref<'titles' | 'hosts' | 'integrations'>('titles');

function handleGovernAction(
	kind: 'noise_title' | 'noise_host' | 'noise_integration',
	row: any,
	cmd: 'alerts' | RuleDraftTarget
) {
	if (cmd === 'alerts') {
		if (kind === 'noise_title') router.push({ path: '/bubusentry/alerts', query: { search: row.title } });
		else if (kind === 'noise_host') router.push({ path: '/bubusentry/alerts', query: { host: row.host } });
		else router.push({ path: '/bubusentry/alerts', query: { integration: String(row.integration_id) } });
		return;
	}
	const wsId = workspaceStore.activeWorkspaceId;
	if (!wsId) return;
	if (cmd === 'silence' ? !canHandle.value : !canConfigure.value) return;
	const matchers = buildMatchersFromNoiseRow(kind, row);
	if (matchers.length === 0) return;
	const prefixKeyMap: Record<RuleDraftTarget, string> = {
		silence: 'message.bubu.workbench.rulePrefill.prefixSilence',
		inhibit: 'message.bubu.workbench.rulePrefill.prefixInhibit',
		drop: 'message.bubu.workbench.rulePrefill.prefixDrop',
		routing: 'message.bubu.workbench.rulePrefill.prefixRouting',
	};
	const subject = kind === 'noise_title' ? row.title : kind === 'noise_host' ? row.host : row.name;
	const draft = saveRuleDraftPrefill({
		workspaceId: wsId,
		target: cmd,
		matchers,
		suggestedName: buildSuggestedRuleName(t(prefixKeyMap[cmd]), subject),
		sourceKind: kind,
		sourceLabel: subject,
	});
	router.push(getRuleDraftRouteLocation(draft));
}

function getCurrentKind(): 'noise_title' | 'noise_host' | 'noise_integration' {
	if (noiseTab.value === 'titles') return 'noise_title';
	if (noiseTab.value === 'hosts') return 'noise_host';
	return 'noise_integration';
}
</script>

<template>
	<el-card shadow="never" class="surface-card">
		<template #header>
			<div class="card-head">
				<span>{{ t('message.bubu.analytics.topNoiseTitle') }}</span>
				<el-radio-group v-model="noiseTab" size="small">
					<el-radio-button value="titles">{{ t('message.bubu.analytics.noiseByTitle') }}</el-radio-button>
					<el-radio-button value="hosts">{{ t('message.bubu.analytics.noiseByHost') }}</el-radio-button>
					<el-radio-button value="integrations">{{ t('message.bubu.analytics.noiseByIntegration') }}</el-radio-button>
				</el-radio-group>
			</div>
		</template>

		<el-table
			:data="
				noiseTab === 'titles'
					? topNoise?.top_titles || []
					: noiseTab === 'hosts'
						? topNoise?.top_hosts || []
						: topNoise?.top_integrations || []
			"
			size="small"
			stripe
		>
			<template v-if="noiseTab === 'titles'">
				<el-table-column prop="severity" :label="t('message.bubu.analytics.colSeverity')" width="64" align="center">
					<template #default="{ row }">
						<el-tag size="small" :type="row.severity === 'P0' ? 'danger' : row.severity === 'P1' ? 'warning' : 'info'">
							{{ row.severity }}
						</el-tag>
					</template>
				</el-table-column>
				<el-table-column prop="title" :label="t('message.bubu.analytics.colAlertTitle')" show-overflow-tooltip />
				<el-table-column prop="alert_count" :label="t('message.bubu.analytics.colDedupCount')" width="78" align="right" />
				<el-table-column prop="total_triggers" :label="t('message.bubu.analytics.colTotalTriggers')" width="80" align="right" />
			</template>
			<template v-else-if="noiseTab === 'hosts'">
				<el-table-column prop="host" :label="t('message.bubu.analytics.colHost')" show-overflow-tooltip />
				<el-table-column prop="alert_count" :label="t('message.bubu.analytics.colDedupCount')" width="82" align="right" />
				<el-table-column prop="total_triggers" :label="t('message.bubu.analytics.colTotalTriggers')" width="82" align="right" />
			</template>
			<template v-else>
				<el-table-column prop="name" :label="t('message.bubu.analytics.colSource')" show-overflow-tooltip />
				<el-table-column prop="adapter_type" :label="t('message.bubu.analytics.colAdapter')" width="100" />
				<el-table-column prop="alert_count" :label="t('message.bubu.analytics.colAlertCount')" width="78" align="right" />
				<el-table-column prop="total_triggers" :label="t('message.bubu.analytics.colTotalTriggers')" width="80" align="right" />
			</template>
			<el-table-column :label="t('message.bubu.workbench.rulePrefill.actionCol')" width="86" align="center">
				<template #default="{ row }">
					<el-dropdown trigger="click" size="small" @command="(cmd: any) => handleGovernAction(getCurrentKind(), row, cmd)">
						<el-button link type="primary" size="small">
							{{ t('message.bubu.workbench.rulePrefill.actionCol') }}
							<el-icon class="el-icon--right"><ArrowDown /></el-icon>
						</el-button>
						<template #dropdown>
							<el-dropdown-menu>
								<el-dropdown-item command="alerts">{{ t('message.bubu.workbench.rulePrefill.viewAlerts') }}</el-dropdown-item>
								<el-dropdown-item v-if="canHandle" divided command="silence">
									{{ t('message.bubu.workbench.rulePrefill.createSilence') }}
								</el-dropdown-item>
								<el-dropdown-item v-if="canConfigure" command="drop">
									{{ t('message.bubu.workbench.rulePrefill.createDrop') }}
								</el-dropdown-item>
								<el-dropdown-item v-if="canConfigure" command="inhibit">
									{{ t('message.bubu.workbench.rulePrefill.createInhibit') }}
								</el-dropdown-item>
								<el-dropdown-item v-if="canConfigure" command="routing">
									{{ t('message.bubu.workbench.rulePrefill.createRouting') }}
								</el-dropdown-item>
							</el-dropdown-menu>
						</template>
					</el-dropdown>
				</template>
			</el-table-column>
		</el-table>
	</el-card>
</template>

<style scoped lang="scss">
.surface-card {
	border-radius: 10px;
}
.card-head {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 8px;
	font-weight: 600;
}
</style>
