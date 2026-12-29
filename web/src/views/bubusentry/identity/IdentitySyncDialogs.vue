<script setup lang="ts">
import { ref } from 'vue';
import { useI18n } from 'vue-i18n';
import {
	identityApi,
	type ExternalUserMappingItem,
	type IdentityProviderItem,
	type IdentitySyncRunItem,
} from '/@/api/bubusentry/identity';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';

defineProps<{
	syncingId: number | null;
}>();

const emit = defineEmits<{
	(e: 'trigger-sync', provider: IdentityProviderItem): void;
	(e: 'runs-updated'): void;
}>();

const { t } = useI18n();

// Dry-Run Preview Dialog
const dryRunVisible = ref(false);
const dryRunLoading = ref(false);
const dryRunProvider = ref<IdentityProviderItem | null>(null);
const dryRunResult = ref<IdentitySyncRunItem | null>(null);

// Synced User Mappings Drawer
const mappingsVisible = ref(false);
const mappingsLoading = ref(false);
const mappingsProvider = ref<IdentityProviderItem | null>(null);
const mappings = ref<ExternalUserMappingItem[]>([]);
const mappingsTotal = ref(0);
const mappingsPage = ref(1);
const mappingsPageSize = ref(20);

// Audit Run Detail Dialog
const runDetailVisible = ref(false);
const viewingRun = ref<IdentitySyncRunItem | null>(null);

async function openDryRun(row: IdentityProviderItem) {
	dryRunProvider.value = row;
	dryRunResult.value = null;
	dryRunVisible.value = true;
	dryRunLoading.value = true;
	try {
		dryRunResult.value = await identityApi.dryRun(row.id);
		emit('runs-updated');
	} finally {
		dryRunLoading.value = false;
	}
}

function closeDryRun() {
	dryRunVisible.value = false;
}

async function openMappings(row: IdentityProviderItem) {
	mappingsProvider.value = row;
	mappingsPage.value = 1;
	mappingsVisible.value = true;
	await loadMappings();
}

async function loadMappings() {
	if (!mappingsProvider.value) return;
	mappingsLoading.value = true;
	try {
		const res = await identityApi.listUserMappings(mappingsProvider.value.id, {
			page: mappingsPage.value,
			page_size: mappingsPageSize.value,
		});
		mappings.value = res.results || [];
		mappingsTotal.value = res.count || 0;
	} finally {
		mappingsLoading.value = false;
	}
}

function viewRunDetail(row: IdentitySyncRunItem) {
	viewingRun.value = row;
	runDetailVisible.value = true;
}

defineExpose({ openDryRun, closeDryRun, openMappings, viewRunDetail });
</script>

<template>
	<!-- Dry-Run Diff Preview Dialog -->
	<el-dialog
		v-model="dryRunVisible"
		:title="t('message.bubu.identity.dryRunTitle', { name: dryRunProvider?.name || '' })"
		width="760px"
	>
		<div v-loading="dryRunLoading">
			<el-alert
				v-if="dryRunResult?.status === 'failed'"
				type="error"
				:closable="false"
				:title="dryRunResult.error_message || t('message.bubu.identity.dryRunFailedFallback')"
			/>
			<template v-else-if="dryRunResult">
				<div class="diff-kpi-row">
					<div class="diff-kpi"><span>{{ t('message.bubu.identity.kpiDeptsCreated') }}</span><strong>{{ dryRunResult.stats_json?.depts_created || 0 }}</strong></div>
					<div class="diff-kpi"><span>{{ t('message.bubu.identity.kpiDeptsUpdated') }}</span><strong>{{ dryRunResult.stats_json?.depts_updated || 0 }}</strong></div>
					<div class="diff-kpi"><span>{{ t('message.bubu.identity.kpiUsersCreated') }}</span><strong>{{ dryRunResult.stats_json?.users_created || 0 }}</strong></div>
					<div class="diff-kpi"><span>{{ t('message.bubu.identity.kpiUsersMatched') }}</span><strong>{{ dryRunResult.stats_json?.users_matched || 0 }}</strong></div>
					<div class="diff-kpi"><span>{{ t('message.bubu.identity.kpiUsersUpdated') }}</span><strong>{{ dryRunResult.stats_json?.users_updated || 0 }}</strong></div>
					<div class="diff-kpi warn"><span>{{ t('message.bubu.identity.kpiUsersDeparted') }}</span><strong>{{ dryRunResult.stats_json?.users_departed || 0 }}</strong></div>
				</div>
				<el-alert
					v-for="(w, i) in dryRunResult.warnings_json || []"
					:key="i"
					type="warning"
					:title="w"
					:closable="false"
					style="margin-bottom: 10px"
				/>
				<div class="diff-section" v-if="(dryRunResult.diff_preview_json?.users_to_create || []).length">
					<h4>{{ t('message.bubu.identity.dryRunUsersToCreateHeading') }}</h4>
					<el-table :data="dryRunResult.diff_preview_json?.users_to_create" size="small" border max-height="200">
						<el-table-column prop="external_id" :label="t('message.bubu.identity.colExternalId')" width="160" />
						<el-table-column prop="name" :label="t('message.bubu.identity.colName')" width="120" />
						<el-table-column prop="mobile" :label="t('message.bubu.identity.colMobile')" width="140" />
						<el-table-column prop="email" :label="t('message.bubu.identity.colEmail')" />
					</el-table>
				</div>
				<div class="diff-section" v-if="(dryRunResult.diff_preview_json?.users_departed || []).length">
					<h4>{{ t('message.bubu.identity.dryRunUsersDepartedHeading') }}</h4>
					<el-table :data="dryRunResult.diff_preview_json?.users_departed" size="small" border max-height="180">
						<el-table-column prop="username" :label="t('message.bubu.identity.colUsername')" width="140" />
						<el-table-column prop="name" :label="t('message.bubu.identity.colName')" width="120" />
						<el-table-column prop="external_id" :label="t('message.bubu.identity.colExternalId')" />
						<el-table-column :label="t('message.bubu.identity.colHandlingAction')" width="145">
							<template #default="{ row }">
								<el-tag size="small" :type="row.will_disable ? 'danger' : 'info'">
									{{
										row.will_disable
											? t('message.bubu.identity.actionWillDisable')
											: t('message.bubu.identity.actionMarkOnly')
									}}
								</el-tag>
							</template>
						</el-table-column>
					</el-table>
				</div>
			</template>
		</div>
		<template #footer>
			<el-button @click="dryRunVisible = false">{{ t('message.bubu.domain.actions.close') }}</el-button>
			<el-button
				v-if="dryRunProvider && dryRunResult?.status === 'succeeded'"
				type="primary"
				:loading="syncingId === dryRunProvider.id"
				@click="emit('trigger-sync', dryRunProvider)"
			>
				{{ t('message.bubu.identity.confirmExecuteSyncBtn') }}
			</el-button>
		</template>
	</el-dialog>

	<!-- Synced User Mappings Drawer -->
	<el-drawer
		v-model="mappingsVisible"
		:title="t('message.bubu.identity.mappingsTitle', { name: mappingsProvider?.name || '' })"
		size="min(780px, 95vw)"
	>
		<div v-loading="mappingsLoading">
			<el-table :data="mappings" size="small" border stripe>
				<el-table-column prop="user_name" :label="t('message.bubu.identity.colName')" width="100" />
				<el-table-column prop="username" :label="t('message.bubu.identity.colSystemAccount')" width="120" />
				<el-table-column prop="external_user_id" :label="t('message.bubu.identity.colExternalImId')" min-width="140" />
				<el-table-column prop="mobile" :label="t('message.bubu.identity.colMobile')" width="120" />
				<el-table-column prop="dept_name" :label="t('message.bubu.identity.colDept')" width="110" />
				<el-table-column :label="t('message.bubu.identity.colStatus')" width="95">
					<template #default="{ row }">
						<el-tag v-if="row.is_departed" size="small" type="danger">{{ t('message.bubu.identity.statusDeparted') }}</el-tag>
						<el-tag v-else-if="!row.is_active" size="small" type="info">{{ t('message.bubu.domain.actions.disabled') }}</el-tag>
						<el-tag v-else size="small" type="success">{{ t('message.bubu.identity.statusNormal') }}</el-tag>
					</template>
				</el-table-column>
			</el-table>
			<PaginationBar
				v-model:page="mappingsPage"
				v-model:page-size="mappingsPageSize"
				:total="mappingsTotal"
				@change="loadMappings"
			/>
		</div>
	</el-drawer>

	<!-- Audit Run Detail Dialog -->
	<el-dialog v-model="runDetailVisible" :title="t('message.bubu.identity.runDetailTitle', { id: viewingRun?.id || '' })" width="680px">
		<pre v-if="viewingRun" class="json-pre">{{ JSON.stringify({ stats: viewingRun.stats_json, warnings: viewingRun.warnings_json, error: viewingRun.error_message, diff: viewingRun.diff_preview_json }, null, 2) }}</pre>
	</el-dialog>
</template>

<style scoped lang="scss">
.diff-kpi-row {
	display: grid;
	grid-template-columns: repeat(6, 1fr);
	gap: 8px;
	margin-bottom: 14px;
}
.diff-kpi {
	background: var(--ah-surface-subtle, #f8fafc);
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 6px;
	padding: 8px 10px;
	text-align: center;
	span {
		display: block;
		font-size: 11.5px;
		color: var(--ah-ink-muted, #64748b);
	}
	strong {
		font-size: 18px;
		color: var(--ah-ink-strong, #0f172a);
	}
	&.warn strong {
		color: #dc2626;
	}
}
.diff-section {
	margin-top: 12px;
	h4 {
		margin: 0 0 6px;
		font-size: 13px;
		color: var(--ah-ink, #1e293b);
	}
}
.json-pre {
	max-height: 460px;
	overflow: auto;
	background: var(--ah-surface-subtle, #f8fafc);
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 6px;
	padding: 12px;
	font-size: 12px;
}
</style>
