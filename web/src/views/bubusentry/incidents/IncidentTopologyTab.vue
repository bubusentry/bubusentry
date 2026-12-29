<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import { useRouter } from 'vue-router';
import type { IncidentTopologySummary } from '/@/api/bubusentry/incident';

defineProps<{
	topology: IncidentTopologySummary;
}>();

const { t } = useI18n();
const router = useRouter();
</script>

<template>
	<div class="incident-topology-tab">
		<div class="insight-toolbar" style="margin-bottom: 10px">
			<div class="insight-toolbar-left" style="flex-wrap: wrap; gap: 6px">
				<template v-if="topology.affected_graphs?.length">
					<span class="topo-muted-label">
						{{ t('message.bubu.incidents.topology.affectedGraphsLabel') }}
					</span>
					<el-tag
						v-for="ag in topology.affected_graphs"
						:key="ag.id"
						size="small"
						type="primary"
						effect="light"
						style="cursor: pointer"
						:title="t('message.bubu.incidents.topology.graphTagTooltip')"
						@click="router.push({ path: '/bubusentry/topology', query: { graph: String(ag.id) } })"
					>
						{{ ag.name }} ↗
					</el-tag>
				</template>
				<span v-else class="topo-muted-label">
					{{ t('message.bubu.incidents.topology.crossGraphView') }}
				</span>
			</div>
			<div>
				<el-button
					link
					type="primary"
					@click="
						router.push({
							path: '/bubusentry/topology',
							query: {
								...(topology.affected_graphs?.length === 1
									? { graph: String(topology.affected_graphs[0].id) }
									: { graph: 'all' }),
								...(topology.root_cause_nodes?.length
									? { node: topology.root_cause_nodes[0] }
									: {}),
							},
						})
					"
				>
					{{ t('message.bubu.incidents.topology.openCanvas') }}
				</el-button>
			</div>
		</div>
		<div style="margin-bottom: 12px">
			<el-alert
				type="warning"
				:closable="false"
				show-icon
				:title="
					t('message.bubu.incidents.topology.suspectedRootCause', {
						nodes:
							topology.root_cause_nodes.join(t('message.bubu.incidents.insightBanner.listSeparator')) ||
							t('message.bubu.incidents.topology.noClearUpstream'),
					})
				"
				:description="topology.summary_text"
			/>
		</div>
		<div style="display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 14px">
			<el-tag
				v-for="node in topology.nodes"
				:key="node.id"
				:type="node.is_root_cause ? 'danger' : node.is_affected ? 'warning' : 'info'"
				:effect="node.is_root_cause ? 'dark' : 'light'"
				style="cursor: pointer"
				:title="t('message.bubu.incidents.topology.nodeTagTooltip')"
				@click="router.push({ path: '/bubusentry/topology', query: { graph: 'all', node: node.id } })"
			>
				{{
					node.is_root_cause
						? t('message.bubu.incidents.topology.rootCauseBadge')
						: node.is_affected
							? t('message.bubu.incidents.topology.affectedBadge')
							: ''
				}}{{ node.id }}
				<span v-if="node.is_shared_hub">{{ t('message.bubu.incidents.topology.sharedHub') }}</span>
				<span v-if="node.alert_count > 0">
					{{ t('message.bubu.incidents.topology.nodeAlertCount', { count: node.alert_count }) }}
				</span>
			</el-tag>
		</div>
		<el-table :data="topology.edges" size="small" border>
			<el-table-column prop="graph_name" :label="t('message.bubu.incidents.topology.colGraphName')" width="130" />
			<el-table-column prop="upstream" :label="t('message.bubu.incidents.topology.colUpstream')" min-width="160" />
			<el-table-column prop="relation_label" :label="t('message.bubu.incidents.topology.colRelation')" width="160" />
			<el-table-column prop="downstream" :label="t('message.bubu.incidents.topology.colDownstream')" min-width="160" />
		</el-table>
	</div>
</template>

<style scoped>
.insight-toolbar {
	display: flex;
	justify-content: space-between;
	align-items: center;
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
.topo-muted-label {
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
}
</style>
