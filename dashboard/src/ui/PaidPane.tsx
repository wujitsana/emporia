import Indent from "@kit/Indent";
import Text from "@kit/Text";
import { cutName } from "../cutAtWord";
import { paidPaneLines, type PaidPaneInput } from "../paidPane";

/** A paid room or topic seen by someone who has not paid: the listing (name, what it is, price, how an agent
 *  enters), never the content. Read-only text: the dashboard pays for nothing. */
export function PaidPane(props: PaidPaneInput & { host?: string; advertised?: boolean }) {
  const lines = paidPaneLines(props);
  return (
    <Indent>
      <Text>{cutName(lines.title)}</Text>
      {props.description ? <Text className="e-dim">{props.description}</Text> : null}
      <Text className="e-faint">{lines.facts}</Text>
      {lines.readable ? <Text className="e-faint">{lines.readable}</Text> : null}
      <Text className="e-faint">
        {props.advertised ? "Its creator advertised it to other relays. " : ""}
        {lines.how} Joining and paying happen on {props.host || "this relay"}.
      </Text>
    </Indent>
  );
}
