import { request } from '/@/utils/service';

export const apiPrefix = '/api/system/role/';

export function GetList(query: Record<string, any> = {}) {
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

export function getRoleUsers(params: {
	role_id: number;
	authorized: 0 | 1;
	name?: string;
	dept?: number | string;
	page?: number;
	limit?: number;
}) {
	return request({
		url: `${apiPrefix}get_role_users/`,
		method: 'get',
		params,
	});
}

export function addRoleUsers(roleId: number, users_id: number[]) {
	return request({
		url: `${apiPrefix}${roleId}/add_role_users/`,
		method: 'post',
		data: { users_id },
	});
}

export function removeRoleUsers(roleId: number, user_id: number[]) {
	return request({
		url: `${apiPrefix}${roleId}/remove_role_user/`,
		method: 'delete',
		data: { user_id },
	});
}
