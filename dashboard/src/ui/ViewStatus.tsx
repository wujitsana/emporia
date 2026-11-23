import AlertBanner from "@kit/AlertBanner";
import BlockLoader from "@kit/BlockLoader";
import Text from "@kit/Text";
import { useFriendlyError } from "../friendlyError";

export function ViewStatus({
  loading,
  error,
  empty,
  emptyHint,
}: {
  loading?: boolean;
  error?: string | null;
  empty?: boolean;
  emptyHint?: string;
}) {
  const friendly = useFriendlyError();
  if (error) {
    return (
      <AlertBanner>{friendly(error)}</AlertBanner>
    );
  }
  if (loading && empty) {
    return (
      <>
        <BlockLoader />
        <br />
      </>
    );
  }
  if (empty && emptyHint) {
    return <Text className="e-faint">{emptyHint}</Text>;
  }
  return null;
}