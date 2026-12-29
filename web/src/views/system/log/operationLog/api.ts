import { request } from '/@/utils/service';

export const apiPrefix = '/api/system/operation_log/';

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
