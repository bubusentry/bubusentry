import { i18n } from '/@/i18n/index';

export interface SystemEnumOption<T = number | string | boolean> {
	value: T;
	label: string;
	tagType?: '' | 'success' | 'warning' | 'danger' | 'info' | 'primary';
}

const tr = (key: string): string => String((i18n.global as any).t(key));

/**
 * Users.GENDER_CHOICES (backend/core/system/models.py): 0=未知, 1=男, 2=女
 */
export function getGenderOptions(): SystemEnumOption<number>[] {
	return [
		{ value: 0, label: tr('message.bubu.systemAdmin.enums.genderUnknown'), tagType: 'info' },
		{ value: 1, label: tr('message.bubu.systemAdmin.enums.genderMale'), tagType: 'primary' },
		{ value: 2, label: tr('message.bubu.systemAdmin.enums.genderFemale'), tagType: 'danger' },
	];
}

export function getGenderLabel(value: unknown): string {
	const num = Number(value);
	const hit = getGenderOptions().find((item) => item.value === num);
	return hit ? hit.label : tr('message.bubu.systemAdmin.enums.genderUnknown');
}

/**
 * Users.USER_TYPE (backend/core/system/models.py): 0=后台用户, 1=前台用户
 */
export function getUserTypeOptions(): SystemEnumOption<number>[] {
	return [
		{ value: 0, label: tr('message.bubu.systemAdmin.enums.userTypeBackend'), tagType: 'primary' },
		{ value: 1, label: tr('message.bubu.systemAdmin.enums.userTypeFrontend'), tagType: 'info' },
	];
}

export function getUserTypeLabel(value: unknown): string {
	const num = Number(value);
	const hit = getUserTypeOptions().find((item) => item.value === num);
	return hit ? hit.label : String(value ?? '-');
}

/**
 * Boolean active status options (enabled / disabled)
 */
export function getActiveStatusOptions(): SystemEnumOption<boolean>[] {
	return [
		{ value: true, label: tr('message.bubu.domain.actions.enabled'), tagType: 'success' },
		{ value: false, label: tr('message.bubu.domain.actions.disabled'), tagType: 'info' },
	];
}

/**
 * Boolean yes / no options
 */
export function getYesNoOptions(): SystemEnumOption<boolean>[] {
	return [
		{ value: true, label: tr('message.bubu.common.yes'), tagType: 'success' },
		{ value: false, label: tr('message.bubu.common.no'), tagType: 'info' },
	];
}

/**
 * LoginLog.LOGIN_TYPE_CHOICES (backend/core/system/models.py): 1=普通登录, 2=微信扫码登录
 */
export function getLoginTypeOptions(): SystemEnumOption<number>[] {
	return [
		{ value: 1, label: tr('message.bubu.systemCrud.log.loginNormal'), tagType: 'primary' },
		{ value: 2, label: tr('message.bubu.systemCrud.log.loginWechat'), tagType: 'success' },
	];
}

export function getLoginTypeLabel(value: unknown): string {
	const num = Number(value);
	const hit = getLoginTypeOptions().find((item) => item.value === num);
	return hit ? hit.label : String(value ?? '-');
}

/**
 * SystemConfig.FORM_ITEM_TYPE_LIST (backend/core/system/models.py)
 */
export function getConfigFormTypeOptions(): SystemEnumOption<number>[] {
	return [
		{ value: 0, label: tr('message.bubu.systemAdmin.configFormTypes.text') },
		{ value: 3, label: tr('message.bubu.systemAdmin.configFormTypes.textarea') },
		{ value: 10, label: tr('message.bubu.systemAdmin.configFormTypes.number') },
		{ value: 9, label: tr('message.bubu.systemAdmin.configFormTypes.switch') },
		{ value: 4, label: tr('message.bubu.systemAdmin.configFormTypes.select') },
		{ value: 6, label: tr('message.bubu.systemAdmin.configFormTypes.radio') },
		{ value: 5, label: tr('message.bubu.systemAdmin.configFormTypes.checkbox') },
		{ value: 1, label: tr('message.bubu.systemAdmin.configFormTypes.datetime') },
		{ value: 2, label: tr('message.bubu.systemAdmin.configFormTypes.date') },
		{ value: 15, label: tr('message.bubu.systemAdmin.configFormTypes.time') },
		{ value: 7, label: tr('message.bubu.systemAdmin.configFormTypes.img') },
		{ value: 12, label: tr('message.bubu.systemAdmin.configFormTypes.imgs') },
		{ value: 8, label: tr('message.bubu.systemAdmin.configFormTypes.file') },
		{ value: 11, label: tr('message.bubu.systemAdmin.configFormTypes.array') },
	];
}

/**
 * Built-in static option sets for system config items (decoupled from retired Dictionary CRUD).
 */
export function getStaticConfigSettingOptions(settingKey: unknown): SystemEnumOption<string>[] {
	const key = typeof settingKey === 'string' ? settingKey.trim() : '';
	if (key === 'gender') {
		return getGenderOptions().map((o) => ({ value: String(o.value), label: o.label }));
	}
	if (key === 'user_type') {
		return getUserTypeOptions().map((o) => ({ value: String(o.value), label: o.label }));
	}
	return [];
}
