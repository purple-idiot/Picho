/**
 * Cloudflare Email Routing Worker -> Picho private mail ingress.
 *
 * Configure the Email Routing rule to send customer-domain mail to this
 * Worker. Set Picho_Ingress_URL and Picho_Ingress_Secret as Worker secrets.
 */
export default {
  async email(message, env) {
    if (!env.PICHO_INGRESS_URL || !env.PICHO_INGRESS_SECRET) {
      throw new Error("Picho mail ingress is not configured");
    }
    if (message.rawSize > 25 * 1024 * 1024) {
      message.setReject("Message exceeds Picho mailbox ingress limit");
      return;
    }

    const raw = await new Response(message.raw).arrayBuffer();
    const timestamp = Math.floor(Date.now() / 1000).toString();
    const sender = message.from || "";
    const recipient = message.to || "";
    const messageId = message.headers.get("Message-ID") || "";
    const encoder = new TextEncoder();
    const prefix = encoder.encode(timestamp + "\n" + sender + "\n" + recipient + "\n" + messageId + "\n");
    const signed = new Uint8Array(prefix.length + raw.byteLength);
    signed.set(prefix, 0);
    signed.set(new Uint8Array(raw), prefix.length);
    const key = await crypto.subtle.importKey(
      "raw",
      encoder.encode(env.PICHO_INGRESS_SECRET),
      { name: "HMAC", hash: "SHA-256" },
      false,
      ["sign"],
    );
    const signature = await crypto.subtle.sign("HMAC", key, signed);
    const hex = [...new Uint8Array(signature)]
      .map((byte) => byte.toString(16).padStart(2, "0"))
      .join("");

    const response = await fetch(env.PICHO_INGRESS_URL, {
      method: "POST",
      headers: {
        "content-type": "application/octet-stream",
        "x-picho-from": sender,
        "x-picho-to": recipient,
        "x-picho-message-id": messageId,
        "x-picho-timestamp": timestamp,
        "x-picho-signature": hex,
      },
      body: raw,
    });
    if (response.status === 422) {
      const detail = await response.text();
      message.setReject("Picho rejected this recipient or message: " + detail.slice(0, 160));
      return;
    }
    if (!response.ok) {
      const detail = await response.text();
      throw new Error("Picho ingress temporarily unavailable: " + response.status + " " + detail);
    }
  },
};
