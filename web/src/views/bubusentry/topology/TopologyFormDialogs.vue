<script setup lang="ts">
import { computed, reactive, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import {
	topologyApi,
	type TopologyEdgeItem,
	type TopologyGraphItem,
	type TopologyRelationType,
} from '/@/api/bubusentry/incident';
import type { TeamItem } from '/@/api/bubusentry/workspace';

const props = defineProps<{
	graphs: TopologyGraphItem[];
	teams: TeamItem[];
	activeGraphId: number | null;
	canHandle: boolean;
}>();

const emit = defineEmits<{
	(e: 'graph-saved', createdGraphId?: number): void;
	(e: 'edge-saved'): void;
}>();

const { t } = useI18n();

const commonKeys = ['service', 'host', 'cluster', 'db', 'redis', 'mq', 'app', 'instance'];
const relationOptions = computed<Array<{ value: TopologyRelationType; label: string }>>(() => [
	{ value: 'depends_on', label: t('message.bubu.topology.relDependsOn') },
	{ value: 'calls', label: t('message.bubu.topology.relCalls') },
	{ value: 'hosted_on', label: t('message.bubu.topology.relHostedOn') },
	{ value: 'contains', label: t('message.bubu.topology.relContains') },
]);

// Graph CRUD dialog
const graphDialogVisible = ref(false);
const editingGraphId = ref<number | null>(null);
const savingGraph = ref(false);
const graphForm = reactive({
	name: '',
	business_domain: '',
	description: '',
	owner_team: null as number | null,
	sort_order: 100,
	is_active: true,
});

// Edge CRUD dialog
const dialogVisible = ref(false);
const editingId = ref<number | null>(null);
const saving = ref(false);
const form = reactive({
	graph: null as number | null,
	upstream_key: 'service',
	upstream_value: '',
	downstream_key: 'service',
	downstream_value: '',
	relation_type: 'depends_on' as TopologyRelationType,
	description: '',
	is_active: true,
});

function openCreateGraph() {
	if (!props.canHandle) return;
	editingGraphId.value = null;
	graphForm.name = '';
	graphForm.business_domain = '';
	graphForm.description = '';
	graphForm.owner_team = null;
	graphForm.sort_order = 100;
	graphForm.is_active = true;
	graphDialogVisible.value = true;
}

function openEditGraph(g: TopologyGraphItem) {
	if (!props.canHandle) return;
	editingGraphId.value = g.id;
	graphForm.name = g.name;
	graphForm.business_domain = g.business_domain || '';
	graphForm.description = g.description || '';
	graphForm.owner_team = g.owner_team;
	graphForm.sort_order = g.sort_order ?? 100;
	graphForm.is_active = g.is_active;
	graphDialogVisible.value = true;
}

async function submitGraph() {
	if (!graphForm.name.trim()) {
		ElMessage.warning(t('message.bubu.topology.graphNameRequired'));
		return;
	}
	savingGraph.value = true;
	try {
		const payload: Partial<TopologyGraphItem> = {
			name: graphForm.name.trim(),
			business_domain: graphForm.business_domain.trim(),
			description: graphForm.description.trim(),
			owner_team: graphForm.owner_team,
			sort_order: graphForm.sort_order,
			is_active: graphForm.is_active,
		};
		let createdId: number | undefined;
		if (editingGraphId.value) {
			await topologyApi.updateGraph(editingGraphId.value, payload);
			ElMessage.success(t('message.bubu.topology.graphUpdatedMsg'));
		} else {
			const created = await topologyApi.createGraph(payload);
			createdId = created.id;
			ElMessage.success(t('message.bubu.topology.graphCreatedMsg'));
		}
		graphDialogVisible.value = false;
		emit('graph-saved', createdId);
	} finally {
		savingGraph.value = false;
	}
}

function openCreateEdge() {
	if (!props.canHandle) return;
	editingId.value = null;
	form.graph = props.activeGraphId ?? props.graphs[0]?.id ?? null;
	form.upstream_key = 'service';
	form.upstream_value = '';
	form.downstream_key = 'service';
	form.downstream_value = '';
	form.relation_type = 'depends_on';
	form.description = '';
	form.is_active = true;
	dialogVisible.value = true;
}

function openEditEdge(row: TopologyEdgeItem) {
	if (!props.canHandle) return;
	editingId.value = row.id;
	form.graph = row.graph ?? null;
	form.upstream_key = row.upstream_key;
	form.upstream_value = row.upstream_value;
	form.downstream_key = row.downstream_key;
	form.downstream_value = row.downstream_value;
	form.relation_type = row.relation_type;
	form.description = row.description || '';
	form.is_active = row.is_active;
	dialogVisible.value = true;
}

async function submitEdge() {
	if (!form.upstream_value.trim() || !form.downstream_value.trim()) {
		ElMessage.warning(t('message.bubu.topology.edgeNodesRequired'));
		return;
	}
	saving.value = true;
	try {
		const payload: Partial<TopologyEdgeItem> = {
			graph: form.graph,
			upstream_key: form.upstream_key.trim() || 'service',
			upstream_value: form.upstream_value.trim(),
			downstream_key: form.downstream_key.trim() || 'service',
			downstream_value: form.downstream_value.trim(),
			relation_type: form.relation_type,
			description: form.description.trim(),
			is_active: form.is_active,
		};
		if (editingId.value) {
			await topologyApi.update(editingId.value, payload);
			ElMessage.success(t('message.bubu.topology.edgeUpdatedMsg'));
		} else {
			await topologyApi.create(payload);
			ElMessage.success(t('message.bubu.topology.edgeCreatedMsg'));
		}
		dialogVisible.value = false;
		emit('edge-saved');
	} finally {
		saving.value = false;
	}
}

defineExpose({ openCreateGraph, openEditGraph, openCreateEdge, openEditEdge });
</script>

<template>
	<!-- Business Topology Graph Create/Edit Dialog -->
	<el-dialog
		v-model="graphDialogVisible"
		:title="editingGraphId ? t('message.bubu.topology.editGraphTitle') : t('message.bubu.topology.createGraphTitle')"
		width="540px"
	>
		<el-form label-width="125px">
			<el-form-item :label="t('message.bubu.topology.fieldGraphName')" required>
				<el-input v-model="graphForm.name" :placeholder="t('message.bubu.topology.fieldGraphNamePlaceholder')" />
			</el-form-item>
			<el-form-item :label="t('message.bubu.topology.fieldBizDomain')">
				<el-input v-model="graphForm.business_domain" :placeholder="t('message.bubu.topology.fieldBizDomainPlaceholder')" />
			</el-form-item>
			<el-form-item :label="t('message.bubu.topology.fieldOwnerTeam')">
				<el-select
					v-model="graphForm.owner_team"
					clearable
					filterable
					style="width: 100%"
					:placeholder="t('message.bubu.topology.fieldOwnerTeamPlaceholder')"
				>
					<el-option v-for="team in teams" :key="team.id" :label="team.name" :value="team.id" />
				</el-select>
			</el-form-item>
			<el-form-item :label="t('message.bubu.topology.fieldSortOrder')">
				<el-input-number v-model="graphForm.sort_order" :min="1" :max="9999" />
			</el-form-item>
			<el-form-item :label="t('message.bubu.topology.fieldDescription')">
				<el-input
					v-model="graphForm.description"
					type="textarea"
					:rows="2"
					:placeholder="t('message.bubu.topology.fieldGraphDescPlaceholder')"
				/>
			</el-form-item>
			<el-form-item :label="t('message.bubu.topology.fieldEnabled')">
				<el-switch v-model="graphForm.is_active" />
			</el-form-item>
		</el-form>
		<template #footer>
			<el-button @click="graphDialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
			<el-button type="primary" :loading="savingGraph" @click="submitGraph">
				{{ editingGraphId ? t('message.bubu.topology.saveChangesBtn') : t('message.bubu.topology.createGraphBtn') }}
			</el-button>
		</template>
	</el-dialog>

	<!-- Edge Create/Edit Dialog -->
	<el-dialog
		v-model="dialogVisible"
		:title="editingId ? t('message.bubu.topology.editEdgeTitle') : t('message.bubu.topology.createEdgeTitle')"
		width="620px"
	>
		<el-form label-position="top">
			<el-form-item :label="t('message.bubu.topology.fieldGraph')">
				<el-select
					v-model="form.graph"
					clearable
					filterable
					style="width: 100%"
					:placeholder="t('message.bubu.topology.fieldGraphPlaceholder')"
				>
					<el-option
						v-for="g in graphs"
						:key="g.id"
						:label="g.business_domain ? `${g.name} (${g.business_domain})` : g.name"
						:value="g.id"
					/>
				</el-select>
			</el-form-item>

			<el-row :gutter="12">
				<el-col :span="9">
					<el-form-item :label="t('message.bubu.topology.fieldUpstreamKey')" required>
						<el-select v-model="form.upstream_key" filterable allow-create default-first-option style="width: 100%">
							<el-option v-for="k in commonKeys" :key="k" :label="k" :value="k" />
						</el-select>
					</el-form-item>
				</el-col>
				<el-col :span="15">
					<el-form-item :label="t('message.bubu.topology.fieldUpstreamValue')" required>
						<el-input v-model="form.upstream_value" :placeholder="t('message.bubu.topology.fieldUpstreamValuePlaceholder')" />
					</el-form-item>
				</el-col>
			</el-row>

			<el-form-item :label="t('message.bubu.topology.fieldRelationType')">
				<el-select v-model="form.relation_type" style="width: 100%">
					<el-option v-for="opt in relationOptions" :key="opt.value" :label="opt.label" :value="opt.value" />
				</el-select>
			</el-form-item>

			<el-row :gutter="12">
				<el-col :span="9">
					<el-form-item :label="t('message.bubu.topology.fieldDownstreamKey')" required>
						<el-select v-model="form.downstream_key" filterable allow-create default-first-option style="width: 100%">
							<el-option v-for="k in commonKeys" :key="k" :label="k" :value="k" />
						</el-select>
					</el-form-item>
				</el-col>
				<el-col :span="15">
					<el-form-item :label="t('message.bubu.topology.fieldDownstreamValue')" required>
						<el-input v-model="form.downstream_value" :placeholder="t('message.bubu.topology.fieldDownstreamValuePlaceholder')" />
					</el-form-item>
				</el-col>
			</el-row>

			<el-form-item :label="t('message.bubu.topology.fieldDescription')">
				<el-input v-model="form.description" :placeholder="t('message.bubu.topology.fieldEdgeDescPlaceholder')" />
			</el-form-item>
			<el-form-item :label="t('message.bubu.topology.fieldEnabled')">
				<el-switch v-model="form.is_active" />
			</el-form-item>
		</el-form>
		<template #footer>
			<el-button @click="dialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
			<el-button type="primary" :loading="saving" @click="submitEdge">
				{{ editingId ? t('message.bubu.topology.saveChangesBtn') : t('message.bubu.topology.createEdgeBtn') }}
			</el-button>
		</template>
	</el-dialog>
</template>
