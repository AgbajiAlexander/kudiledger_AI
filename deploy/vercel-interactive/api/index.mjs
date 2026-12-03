import { createGateway } from "../gateway.mjs";

const gateway = createGateway({
  origin: process.env.KUDILEDGER_UPSTREAM_ORIGIN,
  secret: process.env.KUDILEDGER_ORIGIN_SECRET,
});

export default {
  fetch(request) {
    const target = request.url.replace(/^https?:\/\/[^/?#]+/i, "");
    return gateway(request, target);
  },
};
