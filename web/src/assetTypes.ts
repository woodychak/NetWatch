/** Asset types (code, label) - shared by the asset register and the discovery view. Kept in its own
 * module so pages importing each other never read it before it is initialised. */
export const TYPES: [string, string][] = [["server", "Server"], ["switch", "Switch"], ["firewall", "Firewall"], ["ap", "Access point"],
  ["nas", "NAS"], ["pc", "PC / laptop"], ["printer", "Printer"], ["ups", "UPS"], ["phone", "Phone"], ["other", "Other"]];
