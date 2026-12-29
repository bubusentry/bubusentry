// Optional local plugin registry (legacy third-party plugin scanning removed)
export let pluginsAll: string[] = [];

export const scanAndInstallPlugins = (_app: any) => {
	pluginsAll = [];
};
