<script setup lang="ts">
import { ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import { identityApi } from '/@/api/bubusentry/identity';
import { imIdentityProviderLabel, imIdentityProviderPlaceholder } from '/@/utils/pluginI18n';
import type { IdentityProviderMeta } from '/@/api/bubusentry/oncall';

const props = defineProps<{
	identityProviders: IdentityProviderMeta[];
}>();

const emit = defineEmits<{
	(e: 'saved'): void;
}>();

const { t } = useI18n();

const visible = ref(false);
const saving = ref(false);
const targetUser = ref<Record<string, any> | null>(null);
const imForm = ref<Record<string, string>>({});

let sessionSeq = 0;

function invalidateSession() {
	sessionSeq += 1;
	saving.value = false;
}

watch(
	visible,
	(val) => {
		if (!val) {
			invalidateSession();
		}
	},
	{ flush: 'sync' }
);

function open(row: Record<string, any>) {
	invalidateSession();
	targetUser.value = { ...row };
	const bindings = row.im_bindings || {};
	const extMap =
		bindings.external_identities && typeof bindings.external_identities === 'object'
			? bindings.external_identities
			: {};
	const next: Record<string, string> = {};
	for (const prov of props.identityProviders) {
		next[prov.provider] = String(
			extMap[prov.provider] ?? (prov.legacy_field ? bindings[prov.legacy_field] : '') ?? ''
		).trim();
	}
	for (const [k, v] of Object.entries(extMap)) {
		if (!(k in next) && String(v || '').trim()) {
			next[k] = String(v).trim();
		}
	}
	imForm.value = next;
	visible.value = true;
}

function close() {
	visible.value = false;
}

async function save() {
	if (!targetUser.value) return;
	const mySession = sessionSeq;
	const targetId = targetUser.value.id;
	const externalIdentities: Record<string, string> = {};
	for (const prov of props.identityProviders) {
		externalIdentities[prov.provider] = String(imForm.value[prov.provider] || '').trim();
	}
	for (const [k, v] of Object.entries(imForm.value)) {
		if (!(k in externalIdentities)) {
			externalIdentities[k] = String(v || '').trim();
		}
	}
	saving.value = true;
	try {
		await identityApi.updateUserImBinding(targetId, {
			external_identities: externalIdentities,
		});
		if (mySession === sessionSeq) {
			ElMessage.success(t('message.bubu.sysRoleUser.userPage.imMappingUpdated'));
			visible.value = false;
		}
		emit('saved');
	} finally {
		if (mySession === sessionSeq) {
			saving.value = false;
		}
	}
}

defineExpose({ open, close });
</script>

<template>
	<el-dialog
		v-model="visible"
		:title="t('message.bubu.sysRoleUser.userPage.imOverrideDialogTitle', { user: targetUser?.name || targetUser?.username || '' })"
		width="460px"
		append-to-body
	>
		<el-alert
			type="info"
			:closable="false"
			:title="t('message.bubu.sysRoleUser.userPage.imOverrideAlert')"
			style="margin-bottom: 14px"
		/>
		<el-form label-position="top">
			<el-form-item v-for="prov in identityProviders" :key="prov.provider" :label="imIdentityProviderLabel(prov.provider, prov.label)">
				<el-input
					v-model="imForm[prov.provider]"
					clearable
					:placeholder="imIdentityProviderPlaceholder(prov.provider, prov.placeholder || t('message.bubu.sysRoleUser.userPage.imUnbindPlaceholder'))"
				/>
			</el-form-item>
			<div v-if="identityProviders.length === 0" class="sys-muted-text">
				{{ t('message.bubu.sysRoleUser.userPage.noIdentityProviders') }}
			</div>
		</el-form>
		<template #footer>
			<el-button @click="close">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
			<el-button type="primary" :loading="saving" @click="save">
				{{ t('message.bubu.sysRoleUser.userPage.saveMappingBtn') }}
			</el-button>
		</template>
	</el-dialog>
</template>

<style scoped lang="scss">
.sys-muted-text {
	font-size: 12px;
	color: var(--ah-ink-muted, var(--el-text-color-secondary));
}
</style>
