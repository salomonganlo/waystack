/** An assistant's ID with every character that is not plain (ASCII) as its code, `\u{441}`: some
 * letters of other alphabets look just like ours, and would pass for another site's address. */
export function plainId(clientId: string): string {
  return clientId.replace(/[^\x21-\x7e]/gu, (char) => `\\u{${char.codePointAt(0)?.toString(16)}}`);
}
