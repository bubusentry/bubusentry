import { defineStore } from 'pinia';
import { ConfigStates } from './interface';
import { request } from '../utils/service';
export const urlPrefix = '/api/init/settings/';

export const PUBLIC_SYSTEM_CONFIG_KEYS = new Set<string>([
	'base.web_title',
	'base.web_favicon',
	'base.captcha_state',
	'login.site_title',
	'login.site_name',
	'login.site_logo',
	'login.login_background',
	'login.copyright',
	'login.keep_record',
	'login.help_url',
	'login.privacy_url',
	'login.clause_url',
]);

export function sanitizePublicSystemConfig(raw: Record<string, any> | null | undefined): Record<string, any> {
	const cleaned: Record<string, any> = {};
	if (!raw || typeof raw !== 'object') return cleaned;
	for (const key of Object.keys(raw)) {
		if (PUBLIC_SYSTEM_CONFIG_KEYS.has(key)) {
			cleaned[key] = raw[key];
		}
	}
	return cleaned;
}

/**
 * 系统公开初始化配置数据（严禁缓存或持久化密码/密钥等敏感配置）
 * @methods getSystemConfigs 获取系统公开初始化配置数据
 */
export const SystemConfigStore = defineStore('SystemConfig', {
	state: (): ConfigStates => ({
		systemConfig: {},
	}),
	actions: {
		async getSystemConfigs() {
			this.systemConfig = sanitizePublicSystemConfig(this.systemConfig);
			return request({
				url: urlPrefix,
				method: 'get',
			}).then((ret: { data: Record<string, any> }) => {
				this.systemConfig = sanitizePublicSystemConfig(ret?.data);
			});
		},
	},
	persist: {
		enabled: true,
	},
});
