<template>
	<div class="other-fast-way" v-if="ssoProviders.length > 0">
		<div class="fast-title"><span>{{ t('message.bubu.login.ssoTab') }}</span></div>
		<div class="sso-btn-list">
			<el-button
				v-for="p in ssoProviders"
				:key="p.id"
				round
				plain
				:loading="loadingId === p.id"
				class="sso-btn"
				@click="handleSsoClick(p)"
			>
				<span
					class="sso-dot"
					:style="{ backgroundColor: brandMeta[p.plugin_type]?.color || '#2563EB' }"
				/>
				<span>{{ p.name || getBrandLabel(p.plugin_type) }}</span>
			</el-button>
		</div>
	</div>
</template>

<script setup lang="ts" name="loginOAuth2">
import { ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import { publicAuthApi } from '/@/api/bubusentry/identity';

const { t } = useI18n();

const props = withDefaults(
	defineProps<{
		ssoProviders?: Array<{ id: number; name: string; plugin_type: string; display_name: string }>;
	}>(),
	{
		ssoProviders: () => [],
	}
);

const loadingId = ref<number | null>(null);
const brandMeta: Record<string, { labelKey: string; color: string }> = {
	wecom_directory: { labelKey: 'message.bubu.sysMisc.login.ssoWecom', color: '#07C160' },
	feishu_directory: { labelKey: 'message.bubu.sysMisc.login.ssoFeishu', color: '#2563EB' },
	dingtalk_directory: { labelKey: 'message.bubu.sysMisc.login.ssoDingtalk', color: '#0284C7' },
};

function getBrandLabel(pluginType: string): string {
	const meta = brandMeta[pluginType];
	return meta ? t(meta.labelKey) : t('message.bubu.sysMisc.login.ssoFallback');
}

async function handleSsoClick(provider: { id: number; name: string; plugin_type: string }) {
	loadingId.value = provider.id;
	try {
		// Avoid '#' fragment in OAuth2 redirect_uri for strict WeCom / Feishu / DingTalk domain validation
		const redirectUri = `${window.location.origin}/?sso_provider=${provider.id}`;
		const res = await publicAuthApi.getSsoAuthorize(provider.id, redirectUri);
		window.location.href = res.authorize_url;
	} catch (err: any) {
		ElMessage.error(err?.response?.data?.detail || err?.message || t('message.bubu.sysMisc.login.ssoInitFailed'));
		loadingId.value = null;
	}
}
</script>

<style scoped lang="scss">
.other-fast-way {
	margin-top: 18px;
	position: relative;
	z-index: 1;
	.fast-title {
		display: flex;
		align-items: center;
		justify-content: center;
		span {
			color: #94a3b8;
			font-size: 12px;
			padding: 0 12px;
			white-space: nowrap;
		}
		&:before,
		&:after {
			content: '';
			flex: 1;
			height: 1px;
			background: var(--ah-border, #e2e8f0);
		}
	}
}
.sso-btn-list {
	display: flex;
	justify-content: center;
	flex-wrap: wrap;
	gap: 8px;
	margin-top: 12px;
}
.sso-btn {
	display: inline-flex;
	align-items: center;
	gap: 6px;
}
.sso-dot {
	width: 8px;
	height: 8px;
	border-radius: 50%;
	display: inline-block;
	margin-right: 4px;
}
</style>
