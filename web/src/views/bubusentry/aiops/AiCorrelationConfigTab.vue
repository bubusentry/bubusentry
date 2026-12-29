<script setup lang="ts">
import { reactive, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import { insightApi, type WorkspaceInsightConfig } from '/@/api/bubusentry/insights';

const props = defineProps<{
	getWorkspaceId: () => number | null;
	getWorkspaceScopeGen: () => number;
	canConfigure: boolean;
}>();

const { t } = useI18n();

function createDefaultCorrForm(): WorkspaceInsightConfig {
	return {
		change_window_before_minutes: 30,
		change_window_after_minutes: 15,
		change_match_keys: ['service', 'env', 'cluster', 'app', 'host'],
		similar_lookback_days: 90,
		similar_match_keys: ['service', 'env', 'alertname', 'host', 'cluster'],
		similar_min_score: 0.15,
		similar_max_results: 5,
		ai_enabled: false,
		ai_provider_name: '',
		ai_base_url: '',
		ai_model: '',
		ai_timeout_seconds: 30,
		ai_temperature: 0.2,
		ai_system_prompt: '',
	};
}

const corrLoading = ref(false);
const corrSaving = ref(false);
const corrForm = reactive<WorkspaceInsightConfig>(createDefaultCorrForm());

let fetchSeq = 0;
let saveSessionSeq = 0;

function isScopeValid(reqWsId: number | null, reqScopeGen: number): boolean {
	return reqWsId !== null && reqWsId === props.getWorkspaceId() && reqScopeGen === props.getWorkspaceScopeGen();
}

function resetWorkspaceState() {
	fetchSeq += 1;
	saveSessionSeq += 1;
	corrLoading.value = false;
	corrSaving.value = false;
	Object.assign(corrForm, createDefaultCorrForm());
}

async function loadWorkspaceData() {
	const reqWsId = props.getWorkspaceId();
	if (!reqWsId) return;
	const reqScopeGen = props.getWorkspaceScopeGen();
	fetchSeq += 1;
	const myFetch = fetchSeq;
	corrLoading.value = true;
	try {
		const res = await insightApi.getConfig();
		if (!isScopeValid(reqWsId, reqScopeGen) || myFetch !== fetchSeq) return;
		Object.assign(corrForm, res);
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen) && myFetch === fetchSeq) {
			corrLoading.value = false;
		}
	}
}

async function saveCorrelation() {
	const reqWsId = props.getWorkspaceId();
	if (!reqWsId || !props.canConfigure) return;
	const reqScopeGen = props.getWorkspaceScopeGen();
	saveSessionSeq += 1;
	const mySave = saveSessionSeq;
	corrSaving.value = true;
	try {
		const saved = await insightApi.updateConfig({
			change_window_before_minutes: corrForm.change_window_before_minutes,
			change_window_after_minutes: corrForm.change_window_after_minutes,
			change_match_keys: corrForm.change_match_keys,
			similar_lookback_days: corrForm.similar_lookback_days,
			similar_match_keys: corrForm.similar_match_keys,
			similar_min_score: corrForm.similar_min_score,
			similar_max_results: corrForm.similar_max_results,
		});
		if (!isScopeValid(reqWsId, reqScopeGen) || mySave !== saveSessionSeq) return;
		Object.assign(corrForm, saved);
		ElMessage.success(t('message.bubu.aiops.config.saveCorrelationSuccess'));
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen) && mySave === saveSessionSeq) {
			corrSaving.value = false;
		}
	}
}

defineExpose({ loadWorkspaceData, resetWorkspaceState });
</script>

<template>
	<div v-loading="corrLoading" class="hub-section">
		<el-form label-position="top" :disabled="!canConfigure">
			<div class="cfg-card">
				<div class="cfg-card-title">{{ t('message.bubu.aiops.config.corrCardTitle') }}</div>
				<div class="field-help" style="margin-bottom: 12px">{{ t('message.bubu.aiops.config.corrCardHelp') }}</div>
				<el-row :gutter="14">
					<el-col :span="6">
						<el-form-item :label="t('message.bubu.aiops.config.changeBeforeMinutes')">
							<el-input-number v-model="corrForm.change_window_before_minutes" :min="1" :max="1440" style="width: 100%" />
						</el-form-item>
					</el-col>
					<el-col :span="6">
						<el-form-item :label="t('message.bubu.aiops.config.changeAfterMinutes')">
							<el-input-number v-model="corrForm.change_window_after_minutes" :min="0" :max="720" style="width: 100%" />
						</el-form-item>
					</el-col>
					<el-col :span="12">
						<el-form-item :label="t('message.bubu.aiops.config.changeMatchKeys')">
							<el-select v-model="corrForm.change_match_keys" multiple filterable allow-create style="width: 100%">
								<el-option v-for="k in ['service', 'env', 'cluster', 'app', 'host', 'namespace']" :key="k" :label="k" :value="k" />
							</el-select>
						</el-form-item>
					</el-col>
				</el-row>
				<el-row :gutter="14">
					<el-col :span="6">
						<el-form-item :label="t('message.bubu.aiops.config.similarLookbackDays')">
							<el-input-number v-model="corrForm.similar_lookback_days" :min="1" :max="365" style="width: 100%" />
						</el-form-item>
					</el-col>
					<el-col :span="6">
						<el-form-item :label="t('message.bubu.aiops.config.similarMinScore')">
							<el-input-number v-model="corrForm.similar_min_score" :min="0" :max="1" :step="0.05" style="width: 100%" />
						</el-form-item>
					</el-col>
					<el-col :span="6">
						<el-form-item :label="t('message.bubu.aiops.config.similarMaxResults')">
							<el-input-number v-model="corrForm.similar_max_results" :min="1" :max="20" style="width: 100%" />
						</el-form-item>
					</el-col>
					<el-col :span="6">
						<el-form-item :label="t('message.bubu.aiops.config.similarMatchKeys')">
							<el-select v-model="corrForm.similar_match_keys" multiple filterable allow-create style="width: 100%">
								<el-option v-for="k in ['service', 'env', 'alertname', 'host', 'cluster', 'app']" :key="k" :label="k" :value="k" />
							</el-select>
						</el-form-item>
					</el-col>
				</el-row>
			</div>
			<div v-if="canConfigure" class="cfg-footer">
				<el-button type="primary" :loading="corrSaving" @click="saveCorrelation">{{ t('message.bubu.aiops.config.saveCorrelationBtn') }}</el-button>
			</div>
		</el-form>
	</div>
</template>

<style scoped>
.hub-section {
	display: flex;
	flex-direction: column;
	gap: 14px;
}
.cfg-card {
	border: 1px solid var(--ah-border, #e5e7eb);
	border-radius: 10px;
	padding: 14px 16px;
	background: var(--ah-surface-subtle, #fafafa);
	margin-bottom: 12px;
}
.cfg-card-title {
	font-size: 14px;
	font-weight: 700;
	color: var(--ah-ink-strong, #111827);
	margin-bottom: 12px;
}
.cfg-footer {
	display: flex;
	justify-content: flex-end;
	gap: 10px;
}
.field-help {
	margin-top: 4px;
	font-size: 12px;
	line-height: 1.45;
	color: var(--ah-ink-muted, #64748b);
}
</style>
