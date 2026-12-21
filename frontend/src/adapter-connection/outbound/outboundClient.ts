import type { ProtocolEnvelope } from "../../types/protocol.js";

export interface AdapterOutboundClient {
  canSend: () => boolean;
  send: <TPayload>(
    type: string,
    payload: TPayload,
    turnId?: string | null,
    messageId?: string,
  ) => boolean;
  sendBinary: (payload: ArrayBuffer) => boolean;
}

export interface AdapterOutboundClientDeps {
  getSocket: () => WebSocket | null;
  buildEnvelope: <TPayload>(
    type: string,
    payload: TPayload,
    turnId?: string | null,
    messageId?: string,
  ) => ProtocolEnvelope<TPayload>;
}

export function createAdapterOutboundClient(
  deps: AdapterOutboundClientDeps,
): AdapterOutboundClient {
  function canSend(): boolean {
    const socket = deps.getSocket();
    return Boolean(socket && socket.readyState === WebSocket.OPEN);
  }

  function send<TPayload>(
    type: string,
    payload: TPayload,
    turnId?: string | null,
    messageId?: string,
  ): boolean {
    const socket = deps.getSocket();
    if (!socket || socket.readyState !== WebSocket.OPEN) {
      return false;
    }

    try {
      socket.send(
        JSON.stringify(
          deps.buildEnvelope(type, payload, turnId, messageId),
        ),
      );
      return true;
    } catch (error) {
      console.warn("[Connection] failed to send outbound protocol message.", type, error);
      return false;
    }
  }

  function sendBinary(payload: ArrayBuffer): boolean {
    const socket = deps.getSocket();
    if (!socket || socket.readyState !== WebSocket.OPEN) return false;
    try {
      socket.send(payload);
      return true;
    } catch (error) {
      console.warn("[Connection] failed to send outbound binary frame.", error);
      return false;
    }
  }

  return {
    canSend,
    send,
    sendBinary,
  };
}
