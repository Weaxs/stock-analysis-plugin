import { plugin, method, obj, Server, str } from "@earendil-works/pi-roam/v1";

export const stock = plugin("weaxs.stock");

export const Market = stock.remote("market", {
  version: 1,
  params: {},
  hostAddress: () => Server(),
  admission: obj({}),
  state: {},
  methods: {
    request: method(obj({ path: str({ max: 2048 }), method: str({ max: 4 }), body: str({ max: 16384 }) }), str()),
  },
});
