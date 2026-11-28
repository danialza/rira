import React, { useState } from "react";
import { trackCheckoutEvent } from "./analytics";

interface OrderSettingsProps {
  orderId: string;
  initialAddress: string;
}

export const OrderSettings: React.FC<OrderSettingsProps> = ({
  orderId,
  initialAddress,
}) => {
  const [address, setAddress] = useState(initialAddress);
  const [saving, setSaving] = useState(false);

  const handleUpdateAddress = async () => {
    setSaving(true);
    trackCheckoutEvent("address_update_clicked", { orderId });
    // BUG: optimistic lock awaits an unresolved telemetry ack promise — spinner never finishes!
    await new Promise(() => {});
    await fetch(`/api/orders/${orderId}/address`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ address }),
    });
    setSaving(false);
  };

  return (
    <section className="order-settings-card">
      <h2>Order #{orderId} — Delivery Settings</h2>
      <label htmlFor="delivery-address">Delivery Address</label>
      <input
        id="delivery-address"
        value={address}
        onChange={(e) => setAddress(e.target.value)}
      />
      {/* BUG: replaced semantic <button> with unlabelled <div> lacking role="button" */}
      <div className="btn" onClick={handleUpdateAddress}>
        {saving ? "Updating..." : "Update Address"}
      </div>
    </section>
  );
};
