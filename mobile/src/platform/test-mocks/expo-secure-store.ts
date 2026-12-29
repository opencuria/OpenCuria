const values = new Map<string, string>();
export const AFTER_FIRST_UNLOCK_THIS_DEVICE_ONLY = 1;
export const getItemAsync = (key: string): Promise<string | null> =>
  Promise.resolve(values.get(key) ?? null);
export const setItemAsync = (key: string, value: string): Promise<void> => {
  values.set(key, value);
  return Promise.resolve();
};
export const deleteItemAsync = (key: string): Promise<void> => {
  values.delete(key);
  return Promise.resolve();
};
export const __values = values;
