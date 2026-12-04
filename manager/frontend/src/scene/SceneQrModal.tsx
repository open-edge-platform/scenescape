// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { Modal } from "../components/Modal";

type Props = {
  /** `s2://` pairing URI the handheld app scans. */
  uri: string;
  /** Server-generated SVG (segno) of the pairing URI. */
  svg: string;
};

/** Scene pairing QR for the handheld app; opened via the `#scene-qr` header button. */
export function SceneQrModal({ uri, svg }: Props) {
  return (
    <Modal id="scene-qr-modal" title="Scene QR Code">
      <div className="text-center">
        <div
          id="scene-qr-image"
          className="scene-qr-image"
          dangerouslySetInnerHTML={{ __html: svg }}
        />
        <p className="text-muted small mt-3 mb-1">
          Scan with the Scenescape app.
        </p>
        <code id="scene-qr-uri" className="d-block text-break small">
          {uri}
        </code>
      </div>
    </Modal>
  );
}
