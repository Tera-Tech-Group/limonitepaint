//! User-facing names of colour profiles. Built-in ICC descriptions still carry the upstream product name
//! inside craft-cms; LimonitePaint shows its own name instead.

/// The description LimonitePaint shows for a profile. Built-in descriptions that name PhotoCraft are
/// rewritten; any other description is left as it is.
pub(crate) fn branded_profile_description(description: &str) -> String {
    description.replace("PhotoCraft", "LimonitePaint")
}
