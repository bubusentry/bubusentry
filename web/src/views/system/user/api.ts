import { request, downloadFile } from '/@/utils/service';

export const apiPrefix = '/api/system/user/';

export interface UserQueryParams {
	page?: number;
	limit?: number;
	search?: string;
	username?: string;
	name?: string;
	dept?: number | string;
	show_all?: number | string;
	is_active?: boolean | string;
	is_superuser?: boolean | string;
	user_type?: number | string;
	gender?: number | string;
	[key: string]: any;
}

export function GetDept(query: Record<string, any> = {}) {
	return request({
		url: '/api/system/dept/all_dept/',
		method: 'get',
		params: query,
	});
}

export function GetRoles(query: Record<string, any> = { limit: 999 }) {
	return request({
		url: '/api/system/role/',
		method: 'get',
		params: query,
	});
}

export function GetList(query: UserQueryParams = {}) {
	return request({
		url: apiPrefix,
		method: 'get',
		params: query,
	});
}

export function GetObj(id: number | string) {
	return request({
		url: `${apiPrefix}${id}/`,
		method: 'get',
	});
}

export function AddObj(obj: Record<string, any>) {
	return request({
		url: apiPrefix,
		method: 'post',
		data: obj,
	});
}

export function UpdateObj(obj: Record<string, any>) {
	return request({
		url: `${apiPrefix}${obj.id}/`,
		method: 'put',
		data: obj,
	});
}

export function PatchObj(id: number | string, data: Record<string, any>) {
	return request({
		url: `${apiPrefix}${id}/`,
		method: 'patch',
		data,
	});
}

export function DelObj(id: number | string) {
	return request({
		url: `${apiPrefix}${id}/`,
		method: 'delete',
		data: { id },
	});
}

export function MultipleDelete(keys: Array<number | string>) {
	return request({
		url: `${apiPrefix}multiple_delete/`,
		method: 'delete',
		data: { keys },
	});
}

export function exportData(params: Record<string, any> = {}) {
	return downloadFile({
		url: `${apiPrefix}export_data/`,
		params,
		method: 'get',
		filename: 'users_export.xlsx',
	});
}

export function downloadImportTemplate() {
	return downloadFile({
		url: `${apiPrefix}import_data/`,
		params: {},
		method: 'get',
		filename: 'users_import_template.xlsx',
	});
}

export function downloadUpdateTemplate() {
	return downloadFile({
		url: `${apiPrefix}update_template/`,
		params: {},
		method: 'get',
		filename: 'users_update_template.xlsx',
	});
}

export function importUsersByUrl(url: string) {
	return request({
		url: `${apiPrefix}import_data/`,
		method: 'post',
		data: { url },
	});
}

export function resetToDefaultPassword(id: number | string) {
	return request({
		url: `${apiPrefix}${id}/reset_to_default_password/`,
		method: 'put',
	});
}

export function resetCustomPassword(id: number | string, data: { newPassword: string; newPassword2: string }) {
	return request({
		url: `${apiPrefix}${id}/reset_password/`,
		method: 'put',
		data,
	});
}
