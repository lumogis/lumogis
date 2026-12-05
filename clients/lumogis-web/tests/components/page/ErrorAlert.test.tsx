// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";

import { ErrorAlert } from "../../../src/components/page/ErrorAlert";
import { ViewerRoleProvider } from "../../../src/components/page/viewerRole";

const err = { message: "Lumogis couldn't save it.", details: "HTTP 500", code: null, status: 500 };

describe("ErrorAlert", () => {
  it("renders nothing for null", () => {
    const { container } = render(<ErrorAlert error={null} />);
    expect(container).toBeEmptyDOMElement();
  });
  it("renders the plain message in an alert, without details for a member", () => {
    render(<ErrorAlert error={err} />);
    expect(screen.getByRole("alert")).toHaveTextContent("Lumogis couldn't save it.");
    expect(screen.queryByTestId("error-details")).toBeNull();
  });
  it("shows the details disclosure to an admin", () => {
    render(
      <ViewerRoleProvider isAdmin>
        <ErrorAlert error={err} />
      </ViewerRoleProvider>,
    );
    expect(screen.getByTestId("error-details")).toBeInTheDocument();
  });
});
