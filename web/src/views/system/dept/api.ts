import { request } from '/@/utils/service';

export const apiPrefix = '/api/system/dept/';

export function getAllDeptList(params: Record<string, any> = {}) {
	return request({
		url: `${apiPrefix}all_dept/`,
		method: 'get',
		params,
	});
}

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
	});
}

export function deptMoveUp(dept_id: number) {
	return request({
		url: `${apiPrefix}move_up/`,
		method: 'post',
		data: { dept_id },
	});
}

export function deptMoveDown(dept_id: number) {
	return request({
		url: `${apiPrefix}move_down/`,
		method: 'post',
		data: { dept_id },
	});
}

export function getDeptInfoById(deptId: number | string, showAll: number | string = 0) {
	return request({
		url: `${apiPrefix}dept_info/`,
		method: 'get',
		params: { dept_id: deptId, show_all: showAll },
	});
}

export function getDeptUserList(query: Record<string, any> = {}) {
	return request({
		url: '/api/system/user/',
		method: 'get',
		params: query,
	});
}
