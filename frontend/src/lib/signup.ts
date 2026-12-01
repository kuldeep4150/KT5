/* Checks made before asking the server (the server decides). */

/** A mobile number with its country code; spaces, dashes and brackets are allowed. */
export function mobileProblem(value: string): string {
  if (!value.trim()) return "";
  return /^\+[1-9]\d{7,14}$/.test(value.replace(/[ ()-]/g, ""))
    ? "" : "Enter your mobile number with the country code, such as +91 98765 43210.";
}
