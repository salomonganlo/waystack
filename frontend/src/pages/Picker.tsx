import { useChooseDeveloper, useCreateDeveloper, useListDevelopers } from "../api/generated";
import { Button, Card, ErrorMessage, Form, Loaded, muted, Page, TextField } from "../ui";

/** Local mode's way in: choose or create a developer. `App` then sees who is signed in. */
export function Picker() {
  return (
    <Page>
      <Card title="Choose your profile">
        <Developers />
      </Card>
      <Card title="New profile">
        <NewDeveloper />
      </Card>
    </Page>
  );
}

function Developers() {
  const developers = useListDevelopers();
  const choose = useChooseDeveloper();
  return (
    <Loaded query={developers}>
      {(listed) =>
        listed.length === 0 ? (
          <p className={muted}>No profiles yet.</p>
        ) : (
          <>
            <ErrorMessage error={choose.error} />
            <ul className="divide-y divide-slate-100">
              {listed.map(({ id, display_name, email }) => (
                <li
                  key={id}
                  className="flex flex-col items-start gap-x-4 gap-y-1 py-3 sm:flex-row sm:items-center sm:justify-between"
                >
                  <Button
                    look="secondary"
                    className="max-w-full min-w-0 wrap-anywhere"
                    busy={choose.isPending}
                    onClick={() => choose.mutate({ data: { developer_id: id } })}
                  >
                    {display_name}
                  </Button>
                  <small className={`max-w-full min-w-0 wrap-anywhere ${muted}`}>{email}</small>
                </li>
              ))}
            </ul>
          </>
        )
      }
    </Loaded>
  );
}

function NewDeveloper() {
  const create = useCreateDeveloper();
  return (
    <Form
      onSubmit={({ display_name = "", email = "" }) =>
        create.mutate({ data: { display_name, email } })
      }
      error={create.error}
      busy={create.isPending}
      className="grid gap-4 sm:grid-cols-2"
    >
      <TextField label="Display name" name="display_name" required autoComplete="off" />
      <TextField label="Email" name="email" type="email" required autoComplete="off" />
      <div className="sm:col-span-2">
        <Button type="submit">Create profile</Button>
      </div>
    </Form>
  );
}
