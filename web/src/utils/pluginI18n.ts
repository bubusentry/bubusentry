import { i18n } from '/@/i18n/index';

export type PluginFamily =
	| 'integrations'
	| 'notifications'
	| 'aiops'
	| 'cmdb'
	| 'identity'
	| 'openplatform';

function normalizeKeySegment(raw: string | number | boolean | null | undefined): string {
	const s = String(raw ?? '').trim();
	if (!s) return '__empty__';
	return s.replace(/[.:/]/g, '_');
}

function lookupPluginKey(subKey: string, fallback = ''): string {
	const fullKey = `message.bubu.plugins.${subKey}`;
	const globalI18n = i18n.global as any;
	// Track reactive locale dependency explicitly for Vue templates & computed()
	const _loc = globalI18n.locale?.value;
	void _loc;
	if (typeof globalI18n.te === 'function' && !globalI18n.te(fullKey)) {
		return fallback;
	}
	const translated = String(globalI18n.t(fullKey));
	return translated && translated !== fullKey ? translated : fallback;
}

export function pluginName(family: PluginFamily, type?: string | null, fallback?: string): string {
	const key = String(type || '').trim();
	if (!key) return fallback || '';
	return lookupPluginKey(`${family}.${key}.name`, fallback || key);
}

export function pluginDescription(family: PluginFamily, type?: string | null, fallback?: string): string {
	const key = String(type || '').trim();
	if (!key) return fallback || '';
	return lookupPluginKey(`${family}.${key}.description`, fallback || '');
}

export function pluginBadge(family: PluginFamily, type?: string | null, fallback?: string): string {
	const key = String(type || '').trim();
	if (!key) return fallback || '';
	return lookupPluginKey(`${family}.${key}.badge`, fallback || '');
}

export function pluginCallbackLabel(family: PluginFamily, type?: string | null, fallback?: string): string {
	const key = String(type || '').trim();
	if (!key) return fallback || '';
	return lookupPluginKey(`${family}.${key}.callbackLabel`, fallback || '');
}

export function pluginFieldLabel(
	family: PluginFamily,
	type: string | null | undefined,
	fieldKey: string,
	fallback?: string
): string {
	const key = String(type || '').trim();
	if (!key || !fieldKey) return fallback || fieldKey || '';
	return lookupPluginKey(`${family}.${key}.fields.${fieldKey}.label`, fallback || fieldKey);
}

export function pluginFieldPlaceholder(
	family: PluginFamily,
	type: string | null | undefined,
	fieldKey: string,
	fallback?: string
): string {
	const key = String(type || '').trim();
	if (!key || !fieldKey) return fallback || '';
	return lookupPluginKey(`${family}.${key}.fields.${fieldKey}.placeholder`, fallback || '');
}

export function pluginFieldHelp(
	family: PluginFamily,
	type: string | null | undefined,
	fieldKey: string,
	fallback?: string
): string {
	const key = String(type || '').trim();
	if (!key || !fieldKey) return fallback || '';
	return lookupPluginKey(`${family}.${key}.fields.${fieldKey}.help`, fallback || '');
}

export function pluginFieldOptionLabel(
	family: PluginFamily,
	type: string | null | undefined,
	fieldKey: string,
	optionValue: string | number | boolean,
	fallback?: string
): string {
	const key = String(type || '').trim();
	if (!key || !fieldKey) return fallback || String(optionValue ?? '');
	const normVal = normalizeKeySegment(optionValue);
	return lookupPluginKey(`${family}.${key}.fields.${fieldKey}.options.${normVal}`, fallback || String(optionValue ?? ''));
}

export function integrationCategoryLabel(adapterType?: string | null, fallback?: string): string {
	const key = String(adapterType || '').trim();
	if (!key) return fallback || '';
	return lookupPluginKey(`integrations.${key}.category`, fallback || '');
}

export function integrationAuthModeLabel(authModeKey?: string | null, fallback?: string): string {
	const key = String(authModeKey || '').trim();
	if (!key) return fallback || '';
	return lookupPluginKey(`authModes.${key}.label`, fallback || key);
}

export function integrationAuthModeDesc(authModeKey?: string | null, fallback?: string): string {
	const key = String(authModeKey || '').trim();
	if (!key) return fallback || '';
	return lookupPluginKey(`authModes.${key}.description`, fallback || '');
}

export function imIdentityProviderLabel(provider?: string | null, fallback?: string): string {
	const key = String(provider || '').trim();
	if (!key) return fallback || '';
	return lookupPluginKey(`imProviders.${key}.label`, fallback || key);
}

export function imIdentityProviderShortLabel(provider?: string | null, fallback?: string): string {
	const key = String(provider || '').trim();
	if (!key) return fallback || '';
	return lookupPluginKey(`imProviders.${key}.shortLabel`, fallback || key);
}

export function imIdentityProviderPlaceholder(provider?: string | null, fallback?: string): string {
	const key = String(provider || '').trim();
	if (!key) return fallback || '';
	return lookupPluginKey(`imProviders.${key}.placeholder`, fallback || '');
}

export function outboundEventLabel(code?: string | null, fallback?: string): string {
	const key = String(code || '').trim();
	if (!key) return fallback || '';
	return lookupPluginKey(`outboundEvents.${normalizeKeySegment(key)}`, fallback || key);
}

export function outboundEventGroupLabel(code?: string | null, fallbackGroup?: string): string {
	const raw = String(code || '').trim();
	const prefix = raw.includes('.') ? raw.split('.')[0] : raw;
	if (!prefix) return fallbackGroup || '';
	return lookupPluginKey(`outboundEventGroups.${normalizeKeySegment(prefix)}`, fallbackGroup || prefix);
}

export function apiKeyScopeLabel(code?: string | null, fallback?: string): string {
	const key = String(code || '').trim();
	if (!key) return fallback || '';
	return lookupPluginKey(`apiKeyScopes.${normalizeKeySegment(key)}.label`, fallback || key);
}

export function apiKeyScopeDesc(code?: string | null, fallback?: string): string {
	const key = String(code || '').trim();
	if (!key) return fallback || '';
	return lookupPluginKey(`apiKeyScopes.${normalizeKeySegment(key)}.desc`, fallback || '');
}

export function apiKeyScopeGroupLabel(code?: string | null, fallbackGroup?: string): string {
	const key = String(code || '').trim();
	if (!key) return fallbackGroup || '';
	return lookupPluginKey(`apiKeyScopes.${normalizeKeySegment(key)}.group`, fallbackGroup || '');
}

export function builtinAgentToolLabel(toolName?: string | null, fallback?: string): string {
	const key = String(toolName || '').trim();
	if (!key) return fallback || '';
	return lookupPluginKey(`aiopsBuiltinTools.${key}.label`, fallback || key);
}

export function builtinAgentToolDesc(toolName?: string | null, fallback?: string): string {
	const key = String(toolName || '').trim();
	if (!key) return fallback || '';
	return lookupPluginKey(`aiopsBuiltinTools.${key}.description`, fallback || '');
}
